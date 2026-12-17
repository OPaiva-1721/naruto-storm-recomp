import json
import tempfile
import unittest
from pathlib import Path

from recompkit.context import make_context
from recompkit.errors import KitError
from recompkit.manifest import load_backend, load_port
from recompkit.matrix import run_matrix

from fixtures import make_workspace

MATRIX_STAGE = '''import json
import os
import pathlib
import sys

captures = pathlib.Path(os.environ["RECOMPKIT_CAPTURE_DIR"])
captures.mkdir(parents=True, exist_ok=True)
mode = os.environ.get("MATRIX_MODE", "ok")
if mode == "empty":
    raise SystemExit(0)
(captures / "note.txt").write_text(os.environ.get("NOTE", ""), encoding="utf-8")
if mode == "fail":
    print("synthetic scene failure")
    raise SystemExit(3)
if mode == "incomplete":
    summary = {"ok": False, "expected": 1, "captured": 0, "draws": [None]}
else:
    frame = captures / "frame_00"
    frame.mkdir(parents=True, exist_ok=True)
    (frame / "manifest.txt").write_text("op001 DRAW x\\n", encoding="utf-8")
    (frame / "complete").write_text("", encoding="utf-8")
    summary = {"ok": True, "expected": 1, "captured": 1, "draws": [1]}
(captures / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
'''

MATRIX_BACKEND = '''schema = 1

[backend]
name = "fake"
version = "0.1.0"

[[stages]]
name = "cap"
cmd = ["python", "{backend}/matrix_stage.py"]
inputs = ["{elf}"]
outputs = []
'''

MATRIX_PORT = '''schema = 1

[game]
title_id = "BLES12345"
title = "Synthetic Demo"

[backend]
name = "fake"

[paths]
elf = "game/BLES12345/EBOOT.elf"
work = "build/demo"

[[scenes]]
name = "boot"
expect = "pass"
notes = "boots"

[scenes.env]
NOTE = "{scene}:{captures}"

[[scenes]]
name = "village"
expect = "pass"

[[scenes]]
name = "broken"
expect = "unknown"

[scenes.env]
MATRIX_MODE = "fail"

[[scenes]]
name = "empty"
expect = "unknown"

[scenes.env]
MATRIX_MODE = "empty"

[[scenes]]
name = "half"
expect = "unknown"

[scenes.env]
MATRIX_MODE = "incomplete"
'''


def _ctx(root: Path):
    port = load_port(root, "demo")
    return make_context(root, port, load_backend(root, port.backend_name))


class MatrixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        make_workspace(self.root)
        backend = self.root / "backends" / "fake"
        (backend / "backend.toml").write_text(MATRIX_BACKEND, encoding="utf-8")
        (backend / "matrix_stage.py").write_text(MATRIX_STAGE, encoding="utf-8")
        (self.root / "ports" / "demo" / "port.toml").write_text(MATRIX_PORT, encoding="utf-8")
        self.ctx = _ctx(self.root)

    def _run(self, **kwargs):
        kwargs.setdefault("log", lambda _: None)
        return run_matrix(self.ctx, **kwargs)

    def test_runs_every_scene_classifies_and_records_evidence(self):
        result = self._run(run_id="run-1")
        rows = {row["scene"]: row for row in result["report"]["scenes"]}
        self.assertEqual(list(rows), ["boot", "village", "broken", "empty", "half"])
        self.assertEqual(rows["boot"]["result"], "pass")
        self.assertEqual(rows["boot"]["verdict"], "match")
        self.assertEqual(rows["boot"]["detail"], "captured 1/1 frame(s); DRAW 1")
        self.assertEqual(rows["village"]["result"], "pass")
        self.assertEqual(rows["broken"]["result"], "fail")
        self.assertIn("exited with code 3", rows["broken"]["detail"])
        self.assertIn("synthetic scene failure", rows["broken"]["error"])
        self.assertEqual(rows["empty"]["result"], "fail")
        self.assertEqual(rows["empty"]["detail"], "capture directory is empty")
        self.assertEqual(rows["half"]["result"], "fail")
        self.assertEqual(rows["half"]["detail"], "captured 0/1 frame(s); DRAW -")
        self.assertEqual(result["failed"], ["broken", "empty", "half"])
        self.assertEqual(result["report"]["stage"], "cap")
        self.assertTrue(result["path"].is_file())
        self.assertEqual(json.loads(result["path"].read_text(encoding="utf-8")),
                         result["report"])

        captures = self.root / "build" / "demo" / "matrix" / "run-1" / "boot" / "captures"
        self.assertEqual((captures / "note.txt").read_text(encoding="utf-8"),
                         f"boot:{captures.resolve().as_posix()}")
        boot_evidence = self.root / "evidence" / "demo" / "boot.json"
        self.assertTrue(boot_evidence.is_file())
        evidence = json.loads(boot_evidence.read_text(encoding="utf-8"))
        self.assertEqual(evidence["result"], "pass")
        self.assertIn("matrix run-1", evidence["note"])
        self.assertIn("build/demo/matrix/run-1/boot/captures/frame_00/manifest.txt",
                      [item["path"] for item in evidence["artifacts"]])
        broken_evidence = json.loads(
            (self.root / "evidence" / "demo" / "broken.json").read_text(encoding="utf-8"))
        self.assertEqual(broken_evidence["result"], "fail")

    def test_subset_and_no_record(self):
        result = self._run(scenes=["village"], no_record=True, run_id="only-village")
        self.assertEqual([row["scene"] for row in result["report"]["scenes"]], ["village"])
        self.assertEqual(result["failed"], [])
        self.assertFalse(result["report"]["recorded"])
        self.assertIsNone(result["report"]["scenes"][0]["evidence"])
        self.assertFalse((self.root / "evidence" / "demo" / "village.json").exists())

    def test_rejects_unknown_stage_scene_and_duplicate_run_id(self):
        with self.assertRaises(KitError) as exc:
            self._run(stage="ghost")
        self.assertIn("has no stage", exc.exception.message)
        with self.assertRaises(KitError) as exc:
            self._run(scenes=["ghost"])
        self.assertIn("unknown scene", exc.exception.message)
        self._run(run_id="taken")
        with self.assertRaises(KitError) as exc:
            self._run(run_id="taken")
        self.assertIn("already exists", exc.exception.message)

    def test_bad_scene_env_placeholder_is_reported(self):
        port_file = self.root / "ports" / "demo" / "port.toml"
        port_file.write_text(port_file.read_text(encoding="utf-8").replace(
            'NOTE = "{scene}:{captures}"', 'NOTE = "{ghost}"'), encoding="utf-8")
        ctx = _ctx(self.root)
        with self.assertRaises(KitError) as exc:
            run_matrix(ctx, scenes=["boot"], log=lambda _: None)
        self.assertIn("scene 'boot' env NOTE", exc.exception.message)
        self.assertIn("{ghost}", exc.exception.message)

    def test_skipped_stage_is_blocked_and_expect_mismatch(self):
        backend = self.root / "backends" / "fake"
        (backend / "backend.toml").write_text('''schema = 1

[backend]
name = "fake"
version = "0.1.0"

[[stages]]
name = "cap"
optional = true
cmd = ["python", "-c", "pass"]
inputs = ["{work}/missing"]
outputs = []
''', encoding="utf-8")
        ctx = _ctx(self.root)
        result = run_matrix(ctx, scenes=["boot"], no_record=True, log=lambda _: None,
                            run_id="blocked")
        row = result["report"]["scenes"][0]
        self.assertEqual(row["result"], "blocked")
        self.assertEqual(row["verdict"], "regression")
        self.assertEqual(result["failed"], ["boot"])
        self.assertIn("skipped", row["detail"])

    def test_defaults_to_run_stage_when_backend_has_no_cap(self):
        fresh = Path(self.tmp.name) / "run-only"
        make_workspace(fresh)
        ctx = _ctx(fresh)
        for name in ("lift", "build", "package"):
            from recompkit.stages import run_stage
            run_stage(ctx, ctx.backend.stage(name), log=lambda _: None)
        result = run_matrix(ctx, scenes=["boot"], no_record=True, run_id="run-only",
                            log=lambda _: None)
        row = result["report"]["scenes"][0]
        self.assertEqual(result["report"]["stage"], "run")
        self.assertEqual(row["result"], "pass")
        self.assertEqual(row["detail"], "stage finished")
        self.assertEqual(result["failed"], [])


if __name__ == "__main__":
    unittest.main()
