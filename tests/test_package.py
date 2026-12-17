import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from recompkit.context import make_context
from recompkit.errors import KitError
from recompkit.evidence import record
from recompkit.manifest import load_backend, load_port
from recompkit.package import package
from recompkit.stages import run_stage

from fixtures import make_workspace


def _ctx(root: Path):
    port = load_port(root, "demo")
    return make_context(root, port, load_backend(root, port.backend_name))


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        make_workspace(self.root, paths_extra='binary = "{work}/out/game.exe"')
        self.ctx = _ctx(self.root)

    def _run(self, name):
        return run_stage(self.ctx, self.ctx.backend.stage(name), log=lambda _: None)

    def _build(self):
        self._run("lift")
        self._run("build")

    def _append_package(self, text: str):
        port_file = self.ctx.port_dir / "port.toml"
        port_file.write_text(port_file.read_text(encoding="utf-8") + "\n" + text,
                             encoding="utf-8")
        self.ctx = _ctx(self.root)

    def test_requires_built_binary(self):
        with self.assertRaises(KitError) as exc:
            package(self.ctx, log=lambda _: None)
        self.assertIn("port binary not found", exc.exception.message)
        self.assertIn("build", exc.exception.action)

    def test_writes_reproducible_bundle_with_metadata(self):
        self._build()
        record(self.ctx, "boot", "pass", note="first frame")
        controls = self.root / "ports" / "demo" / "controls.ini"
        controls.write_text("pad=0\n", encoding="utf-8")
        (self.root / "ports" / "demo" / "debug.pdb").write_bytes(b"pdb")
        self._append_package("""
[package]
include = ["ports/demo/controls.ini", "ports/demo/debug.pdb"]
exclude = ["*.pdb"]
min_free_bytes = 1024
""")
        first = package(self.ctx, log=lambda _: None)
        second = package(self.ctx, log=lambda _: None)
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertEqual(first["sha256"], hashlib.sha256(first["path"].read_bytes()).hexdigest())
        self.assertEqual(first["payload"], ["game.exe", "ports/demo/controls.ini"])
        with zipfile.ZipFile(first["path"]) as archive:
            names = set(archive.namelist())
            self.assertEqual(names, {
                "release.json", "SHA256SUMS",
                "payload/game.exe", "payload/ports/demo/controls.ini",
            })
            release = json.loads(archive.read("release.json"))
            sums = archive.read("SHA256SUMS").decode("utf-8")
            for line in sums.splitlines():
                digest, name = line.split("  ", 1)
                self.assertEqual(hashlib.sha256(archive.read(name)).hexdigest(), digest)
        self.assertEqual(release["format"], "recompkit-release")
        self.assertEqual(release["game"]["title_id"], "BLES12345")
        self.assertEqual(release["game"]["version"], "01.00")
        self.assertEqual(release["executable"], "game.exe")
        self.assertEqual(release["backend"], {"name": "fake", "version": "0.1.0", "lock": None})
        self.assertEqual(release["min_free_bytes"], 1024)
        self.assertEqual([item["path"] for item in release["payload"]],
                         ["game.exe", "ports/demo/controls.ini"])
        self.assertEqual(release["scenes"][0], {
            "name": "boot", "expect": "unknown", "result": "pass",
            "recorded_at": release["scenes"][0]["recorded_at"],
        })
        self.assertIsNotNone(release["scenes"][0]["recorded_at"])
        self.assertIsNone(release["scenes"][1]["result"])
        self.assertFalse(first["directory"].joinpath("payload", "ports", "demo", "debug.pdb").exists())
        self.assertTrue((first["directory"] / "payload" / "game.exe").is_file())

    def test_include_pattern_without_matches_is_an_error(self):
        self._build()
        self._append_package('\n[package]\ninclude = ["missing/*.txt"]\n')
        with self.assertRaises(KitError) as exc:
            package(self.ctx, log=lambda _: None)
        self.assertIn("matched nothing", exc.exception.message)
        self.assertIn("missing/*.txt", exc.exception.message)

    def test_rejects_forbidden_game_artifact_in_include(self):
        self._build()
        self._append_package('\n[package]\ninclude = ["game/BLES12345/EBOOT.elf"]\n')
        with self.assertRaises(KitError) as exc:
            package(self.ctx, log=lambda _: None)
        self.assertIn("forbidden game artifact", exc.exception.message)

    def test_rejects_forbidden_binary(self):
        self._build()
        port_file = self.ctx.port_dir / "port.toml"
        port_file.write_text(
            port_file.read_text(encoding="utf-8").replace(
                'binary = "{work}/out/game.exe"', 'binary = "game/BLES12345/EBOOT.elf"'),
            encoding="utf-8")
        ctx = _ctx(self.root)
        with self.assertRaises(KitError) as exc:
            package(ctx, log=lambda _: None)
        self.assertIn("forbidden game artifact", exc.exception.message)


if __name__ == "__main__":
    unittest.main()
