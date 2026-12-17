"""The ps3recomp adapter is exercised against stub SDK tools.

No real SDK or dump is needed: stub scripts named like the toolkit's tools
receive the exact arguments the adapter passes and produce the declared
outputs. This catches drift between backend.toml commands and their outputs.
"""

import hashlib
import importlib.util
import json
import os
import struct
import subprocess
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


def _install_stubs(root: Path) -> None:
    tools = root / "external" / "ps3recomp" / "tools"
    tools.mkdir(parents=True)
    for name, source in STUBS.items():
        (tools / name).write_text(source, encoding="utf-8")


_PAYLOAD_BASE = 0x100000
_SEGMENT_OFFSET = 0x1000
_DESC_OFFSET = 0x40
_BINARY_OFFSET = 0x400


def _write_job_elf(path: Path, blobs: list[bytes]) -> list[dict[str, object]]:
    """ELF64 BE with one PT_LOAD holding CellSpursJobHeader descriptors."""
    payload = bytearray(_BINARY_OFFSET + sum(len(blob) for blob in blobs))
    expected = []
    cursor = _BINARY_OFFSET
    for index, blob in enumerate(blobs):
        assert len(blob) % 16 == 0
        header = bytearray(0x30)
        struct.pack_into(">Q", header, 0x00, (_PAYLOAD_BASE + cursor) | 1)
        struct.pack_into(">H", header, 0x08, len(blob) >> 4)
        struct.pack_into(">H", header, 0x0A, 0)
        struct.pack_into(">I", header, 0x10, 0)
        struct.pack_into(">I", header, 0x14, 0)
        struct.pack_into(">I", header, 0x18, 0)
        struct.pack_into(">H", header, 0x1C, 512)
        struct.pack_into(">H", header, 0x1E, 0)
        struct.pack_into(">I", header, 0x24, 0)
        header[0x2C] = 0
        start = _DESC_OFFSET + index * 0x40
        payload[start:start + 0x30] = header
        payload[cursor:cursor + len(blob)] = blob
        expected.append({
            "offset": _SEGMENT_OFFSET + cursor,
            "size": len(blob),
            "sha256": hashlib.sha256(blob).hexdigest(),
            "ea": f"0x{_PAYLOAD_BASE + cursor:08x}",
        })
        cursor += len(blob)

    data = bytearray(_SEGMENT_OFFSET + len(payload))
    ident = b"\x7fELF" + bytes([2, 2, 1, 0]) + b"\x00" * 8
    data[:64] = ident + struct.pack(
        ">HHIQQQIHHHHHH", 2, 21, 1, _PAYLOAD_BASE, 64, 0, 0, 64, 56, 1, 64, 0, 0,
    )
    data[64:120] = struct.pack(
        ">IIQQQQQQ", 1, 5, _SEGMENT_OFFSET, _PAYLOAD_BASE, _PAYLOAD_BASE,
        len(payload), len(payload), 0x1000,
    )
    data[_SEGMENT_OFFSET:_SEGMENT_OFFSET + len(payload)] = payload
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(data))
    return expected


class Ps3RecompBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        make_workspace(self.root, backend="ps3recomp")
        _install_stubs(self.root)
        port = load_port(self.root, "demo")
        self.ctx = make_context(self.root, port, load_backend(self.root, port.backend_name))

    def _run(self, name, **kwargs):
        kwargs.setdefault("log", lambda _: None)
        return run_stage(self.ctx, self.ctx.backend.stage(name), **kwargs)

    def test_backend_loads_with_expected_stages(self):
        names = [s.name for s in self.ctx.backend.stages]
        self.assertEqual(names, ["sdk", "discover", "lift-load", "lift", "hle-nids", "extract-spu",
                                 "lift-spu", "extract-jobs", "lift-jobs", "build", "run", "cap"])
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

    def test_discover_finds_no_jobs_in_default_elf(self):
        self.assertEqual(discover(self.ctx, log=lambda _: None)["jobs"], [])

    def test_extract_jobs_without_candidates_leaves_spujobs_absent(self):
        discover(self.ctx, log=lambda _: None)
        result = self._run("extract-jobs")
        self.assertEqual(result["status"], "ran")
        self.assertFalse((self.ctx.work / "spujobs").exists())
        steps = {step.stage.name: step for step in plan(self.ctx)}
        self.assertEqual(steps["lift-jobs"].status, "skipped")

    def test_run_stage_declares_owned_harness_and_timeout(self):
        stage = self.ctx.backend.stage("run")
        self.assertEqual(stage.harness, "owned")
        self.assertEqual(stage.timeout, 120.0)
        names = [step.stage.name for step in plan(self.ctx)]
        self.assertEqual(names[:2], ["sdk", "discover"])

    def test_cap_stage_declares_owned_harness_and_budget(self):
        stage = self.ctx.backend.stage("cap")
        self.assertEqual(stage.harness, "owned")
        self.assertEqual(stage.timeout, 140.0)
        self.assertEqual(stage.outputs, ())
        self.assertEqual(stage.inputs, ("{binary}", "{elf}"))
        self.assertIn("cap_stage.py", " ".join(stage.cmd or ()))
        self.assertIn("{kit}", stage.cmd or ())

    def test_cap_stage_rejects_stale_capture_before_launch(self):
        binary = self.ctx.work / "build" / "MyGameRecomp.exe"
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_bytes(b"fake")
        stale = self.ctx.work / "cap" / "frame_00" / "manifest.txt"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_text("old capture\n", encoding="utf-8")
        with self.assertRaises(StageError) as exc:
            self._run("cap")
        self.assertIn("capture manifests already exist", exc.exception.message)
        self.assertEqual(stale.read_text(encoding="utf-8"), "old capture\n")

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


class Ps3RecompJobDiscoveryTests(unittest.TestCase):
    BLOBS = [
        b"JOB-ONE!" + bytes(range(56)),
        b"JOB-TWO!" + bytes(range(24)),
    ]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        make_workspace(self.root, backend="ps3recomp", pin_sha=False)
        _install_stubs(self.root)
        self.elf = self.root / "game" / "BLES12345" / "EBOOT.elf"
        self.expected = _write_job_elf(self.elf, self.BLOBS)
        port = load_port(self.root, "demo")
        self.ctx = make_context(self.root, port, load_backend(self.root, port.backend_name))

    def _discover(self):
        return discover(self.ctx, log=lambda _: None)

    def _run(self, name):
        return run_stage(self.ctx, self.ctx.backend.stage(name), log=lambda _: None)

    def test_descriptor_scan_returns_offsets_and_hashes(self):
        doc = self._discover()
        jobs = doc["jobs"]
        self.assertEqual(len(jobs), len(self.expected))
        for job, expected, blob in zip(jobs, self.expected, self.BLOBS):
            self.assertEqual(job["offset"], expected["offset"])
            self.assertEqual(job["size"], len(blob))
            self.assertEqual(job["sha256"], expected["sha256"])
            self.assertEqual(job["ea"], expected["ea"])
            self.assertEqual(job["source"], "elf")
            self.assertNotIn("dumped", job)
            self.assertRegex(job["name"], r"^spujob_[0-9A-F]{16}_%d\.bin$" % len(blob))
        text = (self.root / "ports" / "demo" / "port.discovered.toml").read_text(encoding="utf-8")
        self.assertIn("offset =", text)
        self.assertIn("source = \"elf\"", text)

    def test_discover_reconciles_runtime_dumps(self):
        jobs_dir = self.ctx.work / "spujobs"
        jobs_dir.mkdir(parents=True)
        (jobs_dir / "spujob_0000000000000000_64.bin").write_bytes(self.BLOBS[0])
        doc = self._discover()
        self.assertEqual(len(doc["jobs"]), 2)
        matched = [job for job in doc["jobs"] if job["sha256"] == self.expected[0]["sha256"]]
        self.assertEqual(len(matched), 1)
        self.assertTrue(matched[0]["dumped"])
        self.assertEqual(matched[0]["source"], "elf")

        (jobs_dir / "spujob_DEADBEEF_4.bin").write_bytes(b"\x01\x02\x03\x04")
        doc = self._discover()
        self.assertEqual(len(doc["jobs"]), 3)
        dump = doc["jobs"][-1]
        self.assertEqual(dump["name"], "spujob_DEADBEEF_4.bin")
        self.assertEqual(dump["source"], "runtime-dump")
        self.assertNotIn("offset", dump)

    def test_extract_jobs_writes_verified_files_and_is_idempotent(self):
        doc = self._discover()
        self.assertEqual(self._run("extract-jobs")["status"], "ran")
        for job, blob in zip(doc["jobs"], self.BLOBS):
            target = self.ctx.work / "spujobs" / job["name"]
            self.assertEqual(target.read_bytes(), blob)
        self.assertEqual(self._run("extract-jobs")["status"], "ran")
        for job, blob in zip(doc["jobs"], self.BLOBS):
            self.assertEqual((self.ctx.work / "spujobs" / job["name"]).read_bytes(), blob)
            self.assertFalse((self.ctx.work / "spujobs" / (job["name"] + ".tmp")).exists())

    def test_extract_jobs_rejects_existing_mismatched_file(self):
        doc = self._discover()
        name = doc["jobs"][0]["name"]
        jobs_dir = self.ctx.work / "spujobs"
        jobs_dir.mkdir(parents=True)
        (jobs_dir / name).write_bytes(b"not the job")
        with self.assertRaises(StageError) as exc:
            self._run("extract-jobs")
        self.assertIn("does not match", exc.exception.message)
        self.assertEqual((jobs_dir / name).read_bytes(), b"not the job")

    def test_extract_jobs_rejects_elf_tamper_after_discovery(self):
        doc = self._discover()
        raw = bytearray(self.elf.read_bytes())
        offset = doc["jobs"][0]["offset"]
        raw[offset] ^= 0xFF
        self.elf.write_bytes(bytes(raw))
        with self.assertRaises(StageError) as exc:
            self._run("extract-jobs")
        self.assertIn("hashed", exc.exception.message)
        self.assertFalse((self.ctx.work / "spujobs").exists())

    def test_implausible_descriptor_is_ignored(self):
        raw = bytearray(self.elf.read_bytes())
        struct.pack_into(">I", raw, 0x1000 + 0x40 + 0x10, 2)  # useInOutBuffer = 2
        struct.pack_into(">I", raw, 0x1000 + 0x80 + 0x10, 2)
        self.elf.write_bytes(bytes(raw))
        self.assertEqual(self._discover()["jobs"], [])

    def test_plan_orders_extract_jobs_before_lift_jobs(self):
        names = [step.stage.name for step in plan(self.ctx)]
        self.assertLess(names.index("discover"), names.index("extract-jobs"))
        self.assertLess(names.index("extract-jobs"), names.index("lift-jobs"))
        self.assertLess(names.index("lift-spu"), names.index("lift-jobs"))


class Ps3RecompCapStageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        make_workspace(self.root, backend="ps3recomp", pin_sha=False)
        _install_stubs(self.root)
        self.kit_root = Path(__file__).resolve().parents[1]
        backend = self.root / "backends" / "ps3recomp"
        spec = importlib.util.spec_from_file_location("cap_stage_under_test", backend / "cap_stage.py")
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.binary = self.root / "fakegame.exe"
        self.binary.write_bytes(b"fake")
        self.elf = self.root / "game" / "BLES12345" / "EBOOT.elf"
        self.work = self.root / "build" / "demo"
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))

    def _main(self) -> int:
        return self.mod.main(["cap_stage.py", str(self.binary), str(self.elf),
                              str(self.work), str(self.root), str(self.kit_root)])

    def test_capture_manifests_and_draw_counts(self):
        cap = self.root / "cap"
        manifests = self.mod.capture_manifests(cap, "42:3:2")
        self.assertEqual([m.parent.name for m in manifests], ["frame_00", "frame_01", "frame_02"])
        self.assertTrue(all(m.name == "manifest.txt" for m in manifests))
        for bad in ("42:3", "42:0:1", "-1:1:1", "42:2:0", "a:b:c"):
            with self.assertRaises(ValueError):
                self.mod.parse_capture_frames(bad)
        manifests[0].parent.mkdir(parents=True)
        manifests[0].write_text(
            "header DRAW\nop000 CLEAR\nop001 DRAW  rt=0\nop010 DRAW x\n", encoding="utf-8")
        lines = self.mod.report_draws(manifests, log=lambda _: None)
        self.assertEqual(lines, [
            "frame_00: DRAW=2",
            "frame_01: manifest missing",
            "frame_02: manifest missing",
        ])

    def test_capture_window_reserves_conversion_grace(self):
        self.assertEqual(self.mod.capture_window({"RECOMPKIT_TIMEOUT": "140"}), 130.0)
        self.assertAlmostEqual(self.mod.capture_window({"RECOMPKIT_TIMEOUT": "60"}), 54.0)
        self.assertEqual(self.mod.capture_window({"RUN_SECONDS": "7"}), 7.0)
        self.assertEqual(self.mod.capture_window({}), 130.0)

    def test_cap_stage_runs_with_capture_env_and_reports_draws(self):
        cap_dir = self.root / "capture"
        seen: dict[str, object] = {}

        def fake_run_owned(command, *, cwd, env, log_path, timeout, done_paths):
            seen.update(command=command, cwd=Path(cwd), env=dict(env), timeout=timeout,
                        done=[Path(p) for p in done_paths], log_path=Path(log_path))
            for index, manifest in enumerate(
                    self.mod.capture_manifests(cap_dir, env["RSX_CAP"])):
                manifest.parent.mkdir(parents=True, exist_ok=True)
                manifest.write_text("h\n" + "op001 DRAW rt=0\n" * index, encoding="utf-8")
                manifest.with_name("complete").write_text("", encoding="utf-8")
            return 0

        self.mod.run_owned = fake_run_owned
        for key in ("CAP_TO_PNG", "CAP_DIR", "HDD0_DIR", "RECOMPKIT_CAPTURE_DIR",
                    "RECOMPKIT_SCENE"):
            os.environ.pop(key, None)
        os.environ.update({"CAP_FRAMES": "42:2:3", "CAP_DIR": str(cap_dir),
                           "RECOMPKIT_TIMEOUT": "140",
                           "PS3_DEV_FLASH": "firmware/dev_flash"})
        self.assertEqual(self._main(), 0)
        self.assertEqual(seen["command"], [str(self.binary), str(self.elf)])
        self.assertEqual(seen["cwd"], self.binary.parent)
        env = seen["env"]
        self.assertEqual(env["RSX_CAP"], "42:2:3")
        self.assertEqual(Path(env["RSX_CAP_DIR"]), cap_dir.resolve())
        self.assertEqual(Path(env["PS3_DEV_FLASH"]),
                         (self.root / "firmware" / "dev_flash").resolve())
        self.assertTrue(Path(env["PS3_HDD0_ROOT"]).is_dir())
        self.assertEqual(seen["timeout"], 130.0)
        self.assertEqual([p.parent.name for p in seen["done"]], ["frame_00", "frame_01"])
        report = (cap_dir / "report.txt").read_text(encoding="utf-8")
        self.assertIn("frame_00: DRAW=0", report)
        self.assertIn("frame_01: DRAW=1", report)
        summary = json.loads((cap_dir / "summary.json").read_text(encoding="utf-8"))
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["expected"], 2)
        self.assertEqual(summary["captured"], 2)
        self.assertEqual(summary["draws"], [0, 1])
        self.assertEqual(summary["format"], "recompkit-capture")

    def test_cap_stage_reports_when_window_expires(self):
        cap_dir = self.root / "capture"
        seen: dict[str, object] = {}

        def fake_run_owned(command, **kwargs):
            seen.update(kwargs)
            manifest = self.mod.capture_manifests(cap_dir, kwargs["env"]["RSX_CAP"])[0]
            manifest.parent.mkdir(parents=True, exist_ok=True)
            manifest.write_text("op001 DRAW x\n", encoding="utf-8")
            raise subprocess.TimeoutExpired(command, kwargs.get("timeout") or 0)

        self.mod.run_owned = fake_run_owned
        for key in ("CAP_TO_PNG", "CAP_DIR", "HDD0_DIR", "RECOMPKIT_TIMEOUT",
                    "RECOMPKIT_CAPTURE_DIR"):
            os.environ.pop(key, None)
        os.environ.update({"CAP_FRAMES": "42:1:1", "CAP_DIR": str(cap_dir),
                           "RUN_SECONDS": "0.2"})
        self.assertEqual(self._main(), 0)
        self.assertEqual(seen["timeout"], 0.2)
        report = (cap_dir / "report.txt").read_text(encoding="utf-8")
        self.assertIn("frame_00: DRAW=1", report)
        summary = json.loads((cap_dir / "summary.json").read_text(encoding="utf-8"))
        self.assertFalse(summary["ok"])
        self.assertEqual((summary["expected"], summary["captured"]), (1, 0))
        self.assertEqual(summary["draws"], [1])

    def test_cap_stage_uses_matrix_capture_dir_and_scene(self):
        cap_dir = self.root / "matrix" / "run" / "boot" / "captures"
        seen: dict[str, object] = {}

        def fake_run_owned(command, **kwargs):
            seen.update(kwargs)
            for manifest in self.mod.capture_manifests(cap_dir, kwargs["env"]["RSX_CAP"]):
                manifest.parent.mkdir(parents=True, exist_ok=True)
                manifest.write_text("op001 DRAW x\n", encoding="utf-8")
                manifest.with_name("complete").write_text("", encoding="utf-8")
            return 0

        self.mod.run_owned = fake_run_owned
        for key in ("CAP_TO_PNG", "CAP_DIR", "HDD0_DIR", "RECOMPKIT_TIMEOUT"):
            os.environ.pop(key, None)
        os.environ.update({"CAP_FRAMES": "10:1:1", "RECOMPKIT_CAPTURE_DIR": str(cap_dir),
                           "RECOMPKIT_SCENE": "boot"})
        self.assertEqual(self._main(), 0)
        self.assertEqual(Path(seen["env"]["RSX_CAP_DIR"]), cap_dir.resolve())
        summary = json.loads((cap_dir / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["scene"], "boot")
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["expected"], 1)

    def test_build_summary_requires_complete_markers(self):
        cap = self.root / "summary"
        manifests = self.mod.capture_manifests(cap, "10:2:1")
        manifests[0].parent.mkdir(parents=True)
        manifests[0].write_text("op001 DRAW x\n", encoding="utf-8")
        summary = self.mod.build_summary(manifests, "10:2:1", "boot")
        self.assertEqual((summary["expected"], summary["captured"]), (2, 0))
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["draws"], [1, None])
        manifests[0].with_name("complete").write_text("", encoding="utf-8")
        summary = self.mod.build_summary(manifests, "10:2:1", "boot")
        self.assertEqual((summary["expected"], summary["captured"]), (2, 1))
        self.assertFalse(summary["ok"])

    def test_cap_stage_rejects_stale_capture_without_launching(self):
        cap_dir = self.root / "capture"
        stale = cap_dir / "frame_00" / "manifest.txt"
        stale.parent.mkdir(parents=True)
        stale.write_text("old capture", encoding="utf-8")

        def fail_run_owned(*args, **kwargs):
            raise AssertionError("game must not start with stale captures")

        self.mod.run_owned = fail_run_owned
        os.environ.pop("CAP_TO_PNG", None)
        os.environ.update({"CAP_FRAMES": "42:1:1", "CAP_DIR": str(cap_dir)})
        self.assertEqual(self._main(), 1)
        self.assertEqual(stale.read_text(encoding="utf-8"), "old capture")

    def test_cap_stage_rejects_bad_frames_without_launching(self):
        def fail_run_owned(*args, **kwargs):
            raise AssertionError("game must not start with bad CAP_FRAMES")

        self.mod.run_owned = fail_run_owned
        os.environ.update({"CAP_FRAMES": "42:0:1"})
        self.assertEqual(self._main(), 1)


if __name__ == "__main__":
    unittest.main()
