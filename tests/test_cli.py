import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from recompkit.cli import main

from fixtures import build_elf, make_workspace


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        make_workspace(self.root)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--root", str(self.root), *argv])
        return code, out.getvalue(), err.getvalue()

    def test_plan_and_stage_and_verify(self):
        code, out, _ = self.run_cli("plan", "demo")
        self.assertEqual(code, 0)
        self.assertIn("lift", out)
        code, _, _ = self.run_cli("stage", "demo", "lift")
        self.assertEqual(code, 0)
        for name in ("build", "package", "run"):
            code, _, _ = self.run_cli("stage", "demo", name)
            self.assertEqual(code, 0, name)
        code, out, _ = self.run_cli("verify", "demo", "--publication")
        self.assertEqual(code, 0, out)
        self.assertIn("dump-match", out)

    def test_errors_render_with_next_step(self):
        code, _, err = self.run_cli("stage", "demo", "build")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        self.assertIn("next:", err)

    def test_new_discover_evidence_status(self):
        code, out, _ = self.run_cli("new", "other", "--title-id", "BLES99999",
                                    "--backend", "fake", "--elf", "game/BLES99999/EBOOT.elf")
        self.assertEqual(code, 0, out)
        port_file = self.root / "ports" / "other" / "port.toml"
        self.assertTrue(port_file.is_file())
        build_elf(self.root / "game" / "BLES99999" / "EBOOT.elf")
        code, out, err = self.run_cli("discover", "other")
        self.assertEqual(code, 0, err)
        self.assertIn("imports", out)
        code, out, _ = self.run_cli("evidence", "other", "boot", "--result", "pass", "--note", "first frame")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("status", "other")
        self.assertEqual(code, 0)
        self.assertIn("pass", out)
        self.assertIn("first frame", out)

    def test_unknown_game_is_reported(self):
        code, _, err = self.run_cli("plan", "ghost")
        self.assertEqual(code, 1)
        self.assertIn("port.toml", err)

    def test_no_timeout_flag_runs_interactively(self):
        for name in ("lift", "build", "package"):
            code, _, err = self.run_cli("stage", "demo", name)
            self.assertEqual(code, 0, err)
        code, _, err = self.run_cli("stage", "demo", "run", "--no-timeout")
        self.assertEqual(code, 0, err)
        with self.assertRaises(SystemExit) as exc:
            self.run_cli("stage", "demo", "run", "--timeout", "1", "--no-timeout")
        self.assertEqual(exc.exception.code, 2)

    def test_package_and_matrix_commands(self):
        port_file = self.root / "ports" / "demo" / "port.toml"
        port_file.write_text(port_file.read_text(encoding="utf-8").replace(
            'work = "build/demo"',
            'work = "build/demo"\nbinary = "{work}/out/game.exe"'), encoding="utf-8")
        for name in ("lift", "build", "package"):
            code, _, err = self.run_cli("stage", "demo", name)
            self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("package", "demo")
        self.assertEqual(code, 0, err)
        self.assertIn("sha256", out)
        self.assertTrue(
            (self.root / "build" / "demo" / "package" / "demo-BLES12345.zip").is_file())
        code, out, err = self.run_cli("matrix", "demo", "--run-id", "cli-run")
        self.assertEqual(code, 0, err)
        self.assertIn("boot", out)
        self.assertIn("stage run", out)
        self.assertIn("info", out)
        evidence = self.root / "evidence" / "demo" / "boot.json"
        self.assertTrue(evidence.is_file())
        code, _, err = self.run_cli("matrix", "demo", "--scene", "boot", "--no-record",
                                    "--run-id", "cli-run-2")
        self.assertEqual(code, 0, err)
        self.assertFalse(
            (self.root / "build" / "demo" / "matrix" / "cli-run-2" / "battle").exists())


if __name__ == "__main__":
    unittest.main()
