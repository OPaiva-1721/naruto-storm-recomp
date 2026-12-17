import os
import tempfile
import unittest
from pathlib import Path

from recompkit.context import make_context
from recompkit.errors import ContainmentError, StageError
from recompkit.manifest import load_backend, load_port
from recompkit.plan import format_plan, plan
from recompkit.stages import run_stage

from fixtures import make_workspace


def _ctx(root: Path):
    port = load_port(root, "demo")
    return make_context(root, port, load_backend(root, port.backend_name))


class StageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        make_workspace(self.root)
        self.ctx = _ctx(self.root)

    def _run(self, name, **kwargs):
        kwargs.setdefault("log", lambda _: None)
        return run_stage(self.ctx, self.ctx.backend.stage(name), **kwargs)

    def test_runs_lift_and_then_caches(self):
        first = self._run("lift")
        self.assertEqual(first["status"], "ran")
        header = self.ctx.work / "recompiled" / "ppu_recomp.h"
        self.assertTrue(header.is_file())
        second = self._run("lift")
        self.assertEqual(second["status"], "cached")

    def test_input_change_invalidates_cache(self):
        self._run("lift")
        elf = self.ctx.elf
        elf.write_bytes(elf.read_bytes() + b"\x00")
        steps = {step.stage.name: step for step in plan(self.ctx)}
        self.assertEqual(steps["lift"].status, "stale")
        self.assertEqual(self._run("lift")["status"], "ran")

    def test_dry_run_has_no_side_effects(self):
        result = self._run("lift", dry_run=True)
        self.assertEqual(result["status"], "dry-run")
        self.assertFalse((self.ctx.work / "recompiled").exists())
        self.assertFalse((self.ctx.work / "state.json").exists())

    def test_missing_input_is_actionable(self):
        with self.assertRaises(StageError) as ctx:
            self._run("build")
        self.assertIn("missing input", ctx.exception.message)
        self.assertIn("next:", ctx.exception.render())
        self.assertIn("recompkit plan", ctx.exception.action)

    def test_optional_stage_is_skipped_without_input(self):
        backend_file = self.root / "backends" / "fake" / "backend.toml"
        backend_file.write_text('''schema = 1

[backend]
name = "fake"
version = "0.1.0"

[[stages]]
name = "jobs"
optional = true
cmd = ["python", "-c", "pass"]
inputs = ["{work}/spujobs"]
outputs = ["{work}/spu/jobs.c"]
''', encoding="utf-8")
        ctx = _ctx(self.root)
        stage = ctx.backend.stage("jobs")
        self.assertEqual(run_stage(ctx, stage, log=lambda _: None)["status"], "skipped")
        steps = plan(ctx)
        self.assertEqual(steps[0].status, "skipped")

    def test_contract_violation_when_output_missing(self):
        backend_file = self.root / "backends" / "fake" / "backend.toml"
        backend_file.write_text('''schema = 1

[backend]
name = "fake"
version = "0.1.0"

[[stages]]
name = "liar"
cmd = ["python", "-c", "pass"]
inputs = ["{elf}"]
outputs = ["{work}/never.txt"]
''', encoding="utf-8")
        ctx = _ctx(self.root)
        with self.assertRaises(StageError) as exc:
            run_stage(ctx, ctx.backend.stage("liar"), log=lambda _: None)
        self.assertIn("was not produced", exc.exception.message)

    def test_failing_command_reports_log(self):
        backend_file = self.root / "backends" / "fake" / "backend.toml"
        backend_file.write_text('''schema = 1

[backend]
name = "fake"
version = "0.1.0"

[[stages]]
name = "boom"
cmd = ["python", "-c", "import sys; sys.exit(3)"]
inputs = ["{elf}"]
outputs = ["{work}/x"]
''', encoding="utf-8")
        ctx = _ctx(self.root)
        with self.assertRaises(StageError) as exc:
            run_stage(ctx, ctx.backend.stage("boom"), log=lambda _: None)
        self.assertIn("code 3", exc.exception.message)
        self.assertTrue((ctx.work / "logs" / "boom.log").is_file())

    def test_output_escaping_work_tree_is_rejected(self):
        backend_file = self.root / "backends" / "fake" / "backend.toml"
        backend_file.write_text('''schema = 1

[backend]
name = "fake"
version = "0.1.0"

[[stages]]
name = "escape"
cmd = ["python", "-c", "pass"]
inputs = ["{elf}"]
outputs = ["{root}/escaped.txt"]
''', encoding="utf-8")
        ctx = _ctx(self.root)
        with self.assertRaises(ContainmentError):
            run_stage(ctx, ctx.backend.stage("escape"), log=lambda _: None)
        with self.assertRaises(ContainmentError):
            plan(ctx)

    def test_full_chain_including_hook_and_uncached_run(self):
        for name in ("lift", "build", "package", "run"):
            result = self._run(name)
            self.assertEqual(result["status"], "ran", name)
        packaged = self.ctx.work / "out" / "package.txt"
        self.assertEqual(packaged.read_text(encoding="utf-8"), "fake package\n")
        self.assertEqual(self._run("run")["status"], "ran")

    def test_plan_order_and_statuses(self):
        names = [step.stage.name for step in plan(self.ctx)]
        self.assertEqual(names, ["discover", "lift", "build", "package", "run"])
        text = format_plan(self.ctx, plan(self.ctx))
        self.assertIn("pending", text)
        self._run("lift")
        steps = {step.stage.name: step for step in plan(self.ctx)}
        self.assertEqual(steps["lift"].status, "cached")
        self.assertEqual(steps["build"].status, "pending")

    def test_override_disables_stage(self):
        port_file = self.root / "ports" / "demo" / "port.toml"
        port_file.write_text(port_file.read_text(encoding="utf-8") +
                             '\n[overrides.package]\nenabled = false\n', encoding="utf-8")
        ctx = _ctx(self.root)
        steps = {step.stage.name: step for step in plan(ctx)}
        self.assertEqual(steps["package"].status, "disabled")

    def test_force_reruns(self):
        self._run("lift")
        self.assertEqual(self._run("lift", force=True)["status"], "ran")

    def test_owned_harness_stage_runs_and_times_out(self):
        backend_file = self.root / "backends" / "fake" / "backend.toml"
        backend_file.write_text('''schema = 1

[backend]
name = "fake"
version = "0.1.0"

[[stages]]
name = "ok"
cmd = ["python", "-c", "print('owned')"]
inputs = ["{elf}"]
outputs = []
harness = "owned"
timeout = 20

[[stages]]
name = "slow"
cmd = ["python", "-c", "import time; time.sleep(10)"]
inputs = ["{elf}"]
outputs = []
harness = "owned"
timeout = 0.5
''', encoding="utf-8")
        ctx = _ctx(self.root)
        self.assertEqual(run_stage(ctx, ctx.backend.stage("ok"), log=lambda _: None)["status"], "ran")
        with self.assertRaises(StageError) as exc:
            run_stage(ctx, ctx.backend.stage("slow"), log=lambda _: None)
        self.assertIn("timed out after 0.5s", exc.exception.message)

    def test_timeout(self):
        backend_file = self.root / "backends" / "fake" / "backend.toml"
        backend_file.write_text('''schema = 1

[backend]
name = "fake"
version = "0.1.0"

[[stages]]
name = "slow"
cmd = ["python", "-c", "import time; time.sleep(5)"]
inputs = ["{elf}"]
outputs = []
''', encoding="utf-8")
        ctx = _ctx(self.root)
        with self.assertRaises(StageError) as exc:
            run_stage(ctx, ctx.backend.stage("slow"), timeout=0.3, log=lambda _: None)
        self.assertIn("timed out", exc.exception.message)

    def test_no_timeout_runs_past_stage_timeout(self):
        backend_file = self.root / "backends" / "fake" / "backend.toml"
        backend_file.write_text('''schema = 1

[backend]
name = "fake"
version = "0.1.0"

[[stages]]
name = "slow-ok"
cmd = ["python", "-c", "import time; time.sleep(0.6)"]
inputs = ["{elf}"]
outputs = []
timeout = 0.2
''', encoding="utf-8")
        ctx = _ctx(self.root)
        stage = ctx.backend.stage("slow-ok")
        with self.assertRaises(StageError):
            run_stage(ctx, stage, log=lambda _: None)
        result = run_stage(ctx, stage, no_timeout=True, log=lambda _: None)
        self.assertEqual(result["status"], "ran")

    def test_timeout_and_no_timeout_are_mutually_exclusive(self):
        with self.assertRaises(StageError) as exc:
            self._run("lift", timeout=1, no_timeout=True)
        self.assertIn("mutually exclusive", exc.exception.message)

    def test_effective_timeout_is_exported_to_stage_env(self):
        backend_file = self.root / "backends" / "fake" / "backend.toml"
        backend_file.write_text('''schema = 1

[backend]
name = "fake"
version = "0.1.0"

[[stages]]
name = "envdump"
cmd = ["python", "-c", "import os,pathlib,sys; pathlib.Path(sys.argv[1]).write_text(os.environ.get('RECOMPKIT_TIMEOUT', 'none'))", "{work}/timeout.txt"]
inputs = ["{elf}"]
outputs = []
''', encoding="utf-8")
        ctx = _ctx(self.root)
        stage = ctx.backend.stage("envdump")
        saved = os.environ.pop("RECOMPKIT_TIMEOUT", None)
        if saved is not None:
            self.addCleanup(os.environ.__setitem__, "RECOMPKIT_TIMEOUT", saved)
        target = ctx.work / "timeout.txt"
        run_stage(ctx, stage, timeout=7.5, log=lambda _: None)
        self.assertEqual(target.read_text(encoding="utf-8"), "7.5")
        run_stage(ctx, stage, no_timeout=True, log=lambda _: None)
        self.assertEqual(target.read_text(encoding="utf-8"), "none")


if __name__ == "__main__":
    unittest.main()
