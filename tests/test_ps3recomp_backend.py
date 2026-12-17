"""The ps3recomp adapter is exercised against stub SDK tools.

No real SDK or dump is needed: stub scripts named like the toolkit's tools
receive the exact arguments the adapter passes and produce the declared
outputs. This catches drift between backend.toml commands and their outputs.
"""

import os
import tempfile
import unittest
from pathlib import Path

from recompkit.context import make_context
from recompkit.discover import discover
from recompkit.errors import StageError
from recompkit.manifest import load_backend, load_port
from recompkit.plan import plan
from recompkit.stages import resolve_commands, run_stage

from fixtures import make_workspace

STUBS = {
    "gen_imports.py": (
        "import json, pathlib, sys\n"
        "out = pathlib.Path(sys.argv[sys.argv.index('-o') + 1])\n"
        "out.write_text(json.dumps([\n"
        "  {'lib': 'cellGcmSys', 'nid': '0x11111111', 'stub': '0x1000', 'name': 'cellGcmInit'},\n"
        "  {'lib': 'cellSpurs', 'nid': '0x22222222', 'stub': '0x1020'},\n"
        "  {'lib': 'cellGcmSys', 'nid': '0x33333333', 'stub': '0x1040', 'name': 'cellGcmSetFlip'},\n"
        "]))\n"
    ),
    "ppu_loader.py": (
        "import pathlib, sys\n"
        "elf = pathlib.Path(sys.argv[1]); out = pathlib.Path(sys.argv[sys.argv.index('-o') + 1])\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "(out / (elf.stem + '.functions.json')).write_text('[]')\n"
        "(out / (elf.stem + '.imports.json')).write_text('[]')\n"
    ),
    "ppu_lifter.py": (
        "import pathlib, sys\n"
        "out = pathlib.Path(sys.argv[sys.argv.index('--output') + 1])\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "(out / 'ppu_recomp.h').write_text('/* lifted */')\n"
    ),
    "gen_hle_nids.py": (
        "import pathlib, sys\n"
        "pathlib.Path(sys.argv[sys.argv.index('--out') + 1]).write_text('/* nids */')\n"
    ),
    "extract_spu_images.py": (
        "import pathlib, sys\n"
        "out = pathlib.Path(sys.argv[sys.argv.index('--output') + 1])\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "(out / 'image_0.bin').write_bytes(b'img')\n"
    ),
    "build_spu_workloads.py": (
        "import pathlib, sys\n"
        "out = pathlib.Path(sys.argv[sys.argv.index('--out') + 1])\n"
        "out.parent.mkdir(parents=True, exist_ok=True)\n"
        "out.write_text('/* spu */')\n"
    ),
}


class Ps3RecompBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        make_workspace(self.root, backend="ps3recomp")
        tools = self.root / "external" / "ps3recomp" / "tools"
        tools.mkdir(parents=True)
        for name, source in STUBS.items():
            (tools / name).write_text(source, encoding="utf-8")
        port = load_port(self.root, "demo")
        self.ctx = make_context(self.root, port, load_backend(self.root, port.backend_name))

    def _run(self, name, **kwargs):
        kwargs.setdefault("log", lambda _: None)
        return run_stage(self.ctx, self.ctx.backend.stage(name), **kwargs)

    def test_backend_loads_with_expected_stages(self):
        names = [s.name for s in self.ctx.backend.stages]
        self.assertEqual(names, ["sdk", "discover", "lift-load", "lift", "hle-nids", "extract-spu",
                                 "lift-spu", "lift-jobs", "build", "run"])
        self.assertIsNotNone(self.ctx.backend.lock)

    def test_sdk_stage_depends_on_lock_and_patch(self):
        stage = self.ctx.backend.stage("sdk")
        self.assertEqual(stage.hook, "sdk")
        self.assertEqual(stage.outputs, ())
        self.assertIn("{backend}/lock.json", stage.inputs)
        self.assertIn("{backend}/sdk.patch", stage.inputs)
        commands = resolve_commands(self.ctx, stage)
        self.assertEqual(len(commands), 1)
        self.assertIn("--apply", commands[0])
        self.assertTrue(commands[0][-2].endswith("lock.json"))

    def test_real_lock_pins_patch_and_tree(self):
        import hashlib

        from recompkit.sdk import load_lock

        lock_path = self.root / "backends" / "ps3recomp" / "lock.json"
        lock = load_lock(lock_path)
        self.assertEqual(lock.upstream, "https://github.com/sp00nznet/ps3recomp")
        self.assertIsNotNone(lock.patch)
        self.assertTrue(lock.patch.is_file())
        self.assertEqual(hashlib.sha256(lock.patch.read_bytes()).hexdigest(), lock.sha256)
        self.assertEqual(lock.expected_tree, "81f9a17ef2e139348f6159dff32b3182ccaa54f9")

    def test_run_stage_declares_owned_harness_and_timeout(self):
        stage = self.ctx.backend.stage("run")
        self.assertEqual(stage.harness, "owned")
        self.assertEqual(stage.timeout, 120.0)
        names = [step.stage.name for step in plan(self.ctx)]
        self.assertEqual(names[:2], ["sdk", "discover"])

    def test_discover_resolves_real_imports_and_modules(self):
        doc = discover(self.ctx, log=lambda _: None)
        self.assertEqual(doc["imports"]["source"], "backend")
        self.assertEqual(doc["imports"]["nid_words"], 3)
        self.assertEqual(doc["imports"]["named"], 2)
        self.assertEqual(doc["imports"]["total"], 3)
        self.assertEqual(doc["imports"]["modules"], ["cellGcmSys", "cellSpurs"])
        self.assertEqual(doc["modules"]["names"], ["cellGcmSys", "cellSpurs"])
        self.assertEqual(doc["jobs"], [])

    def test_discover_lists_runtime_dumped_jobs_and_reruns(self):
        self.assertEqual(discover(self.ctx, log=lambda _: None)["jobs"], [])
        jobs_dir = self.ctx.work / "spujobs"
        jobs_dir.mkdir(parents=True, exist_ok=True)
        (jobs_dir / "spujob_DEADBEEF_8.bin").write_bytes(b"12345678")
        doc = discover(self.ctx, log=lambda _: None)
        self.assertEqual(len(doc["jobs"]), 1)
        job = doc["jobs"][0]
        self.assertEqual(job["name"], "spujob_DEADBEEF_8.bin")
        self.assertEqual(job["size"], 8)
        self.assertEqual(job["source"], "runtime-dump")
        self.assertEqual(len(job["sha256"]), 64)

    def test_discover_stage_failure_is_reported(self):
        tool = self.root / "external" / "ps3recomp" / "tools" / "gen_imports.py"
        tool.write_text("import sys; sys.exit(4)\n", encoding="utf-8")
        with self.assertRaises(StageError) as exc:
            discover(self.ctx, log=lambda _: None)
        self.assertIn("gen_imports.py exited 4", exc.exception.message)

    def test_lift_chain_runs_and_caches(self):
        for name in ("lift-load", "lift", "hle-nids"):
            self.assertEqual(self._run(name)["status"], "ran", name)
        header = self.ctx.work / "recompiled" / "ppu_recomp.h"
        self.assertTrue(header.is_file())
        self.assertEqual(self._run("lift")["status"], "cached")

    def test_lift_spu_hook_expands_to_sdk_commands(self):
        self._run("extract-spu")
        commands = resolve_commands(self.ctx, self.ctx.backend.stage("lift-spu"))
        self.assertEqual(len(commands), 1)
        self.assertIn("build_spu_workloads.py", commands[0][1])
        self.assertIn("demo_spu_register_all", commands[0])
        result = self._run("lift-spu")
        self.assertEqual(result["status"], "ran")
        self.assertTrue((self.ctx.work / "spu" / "spu_workloads.c").is_file())

    def test_lift_jobs_is_skipped_without_collected_jobs(self):
        steps = {step.stage.name: step for step in plan(self.ctx)}
        self.assertEqual(steps["lift-jobs"].status, "skipped")

    def test_build_hook_emits_cmake_commands(self):
        self._run("lift-load")
        self._run("lift")
        commands = resolve_commands(self.ctx, self.ctx.backend.stage("build"))
        if os.name == "nt":
            self.assertEqual(len(commands), 1)
            self.assertEqual(commands[0][:3], ["cmd.exe", "/d", "/c"])
            script = Path(commands[0][3])
            self.assertTrue(script.is_file())
            text = script.read_text(encoding="utf-8")
            self.assertIn("vcvars64.bat", text)
            self.assertIn("cmake -S", text)
            self.assertIn("-DPS3RECOMP_DIR=", text)
        else:
            self.assertEqual(len(commands), 3)
            self.assertEqual(commands[0][:3], ["cmake", "-S", commands[0][2]])


if __name__ == "__main__":
    unittest.main()
