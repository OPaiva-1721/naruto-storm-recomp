import tempfile
import unittest
from pathlib import Path

from recompkit.context import make_context
from recompkit.errors import ManifestError
from recompkit.manifest import load_backend, load_port

from fixtures import REPO_ROOT, make_workspace


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        make_workspace(self.root)

    def test_loads_port_and_backend(self):
        port = load_port(self.root, "demo")
        backend = load_backend(self.root, port.backend_name)
        self.assertEqual(port.game.title_id, "BLES12345")
        self.assertEqual(backend.name, "fake")
        self.assertEqual([s.name for s in backend.stages],
                         ["discover", "lift", "build", "package", "run"])

    def test_discovers_real_backends(self):
        for name in ("fake", "ps3recomp", "cmake"):
            backend = load_backend(Path(__file__).resolve().parents[1], name)
            self.assertEqual(backend.name, name)
            self.assertTrue(backend.stages)

    def test_rejects_bad_title_id(self):
        port_file = self.root / "ports" / "demo" / "port.toml"
        port_file.write_text(port_file.read_text(encoding="utf-8").replace("BLES12345", "nope"),
                             encoding="utf-8")
        with self.assertRaises(ManifestError) as ctx:
            load_port(self.root, "demo")
        self.assertIn("title id", ctx.exception.message)

    def test_rejects_unknown_schema(self):
        port_file = self.root / "ports" / "demo" / "port.toml"
        port_file.write_text(port_file.read_text(encoding="utf-8").replace("schema = 1", "schema = 99"),
                             encoding="utf-8")
        with self.assertRaises(ManifestError):
            load_port(self.root, "demo")

    def test_rejects_stage_with_both_cmd_and_hook(self):
        backend_file = self.root / "backends" / "fake" / "backend.toml"
        backend_file.write_text(
            backend_file.read_text(encoding="utf-8") +
            '\n[[stages]]\nname = "bad"\ncmd = ["x"]\nhook = "y"\n',
            encoding="utf-8")
        with self.assertRaises(ManifestError) as ctx:
            load_backend(self.root, "fake")
        self.assertIn("exactly one", ctx.exception.message)

    def test_rejects_unknown_dependency(self):
        backend_file = self.root / "backends" / "fake" / "backend.toml"
        backend_file.write_text(
            backend_file.read_text(encoding="utf-8") +
            '\n[[stages]]\nname = "bad"\ncmd = ["x"]\nneeds = ["ghost"]\n',
            encoding="utf-8")
        with self.assertRaises(ManifestError) as ctx:
            load_backend(self.root, "fake")
        self.assertIn("ghost", ctx.exception.message)

    def test_rejects_bad_harness_and_timeout(self):
        backend_file = self.root / "backends" / "fake" / "backend.toml"
        original = backend_file.read_text(encoding="utf-8")
        backend_file.write_text(original + '\n[[stages]]\nname = "bad"\ncmd = ["x"]\nharness = "magic"\n',
                                encoding="utf-8")
        with self.assertRaises(ManifestError) as ctx:
            load_backend(self.root, "fake")
        self.assertIn("harness", ctx.exception.message)
        backend_file.write_text(original + '\n[[stages]]\nname = "bad"\ncmd = ["x"]\ntimeout = -1\n',
                                encoding="utf-8")
        with self.assertRaises(ManifestError) as ctx:
            load_backend(self.root, "fake")
        self.assertIn("timeout", ctx.exception.message)

    def test_unknown_placeholder_is_rejected(self):
        port = load_port(self.root, "demo")
        backend = load_backend(self.root, port.backend_name)
        ctx = make_context(self.root, port, backend)
        with self.assertRaises(ManifestError) as exc:
            ctx.expand("{work}/{wrok}")
        self.assertIn("wrok", exc.exception.message)
        self.assertIn("{work}", exc.exception.action)

    def test_loads_scene_env_and_package_settings(self):
        port_file = self.root / "ports" / "demo" / "port.toml"
        port_file.write_text(port_file.read_text(encoding="utf-8") + '''
[scenes.env]
CAP_FRAMES = "10:1:1"

[package]
include = ["controls.ini"]
exclude = ["*.pdb"]
min_free_bytes = 4096
''', encoding="utf-8")
        port = load_port(self.root, "demo")
        self.assertEqual(port.scenes[1].name, "battle")
        self.assertEqual(port.scenes[1].env, {"CAP_FRAMES": "10:1:1"})
        self.assertEqual(port.scenes[0].env, {})
        self.assertEqual(port.package.include, ("controls.ini",))
        self.assertEqual(port.package.exclude, ("*.pdb",))
        self.assertEqual(port.package.min_free_bytes, 4096)

    def test_rejects_bad_scene_name_and_package_values(self):
        port_file = self.root / "ports" / "demo" / "port.toml"
        original = port_file.read_text(encoding="utf-8")
        port_file.write_text(original.replace('name = "boot"', 'name = "../boot"'),
                             encoding="utf-8")
        with self.assertRaises(ManifestError) as ctx:
            load_port(self.root, "demo")
        self.assertIn("must match", ctx.exception.message)
        for extra, needle in (
            ('\n[package]\nmin_free_bytes = -1\n', "min_free_bytes"),
            ('\n[package]\ninclude = "controls.ini"\n', "list of strings"),
            ('\n[package]\nunknown = 1\n', "unknown keys"),
            ('\n[scenes.env]\nCAP_FRAMES = 4\n', "must be a string"),
        ):
            port_file.write_text(original + extra, encoding="utf-8")
            with self.assertRaises(ManifestError) as ctx:
                load_port(self.root, "demo")
            self.assertIn(needle, ctx.exception.message)

    def test_placeholders_expand(self):
        port = load_port(self.root, "demo")
        backend = load_backend(self.root, port.backend_name)
        ctx = make_context(self.root, port, backend)
        values = ctx.variables()
        self.assertEqual(values["game"], "demo")
        self.assertEqual(values["stem"], "EBOOT")
        self.assertEqual(values["prefix"], "demo")
        self.assertTrue(values["sdk"].endswith("external/ps3recomp"))
        self.assertEqual(values["kit"], REPO_ROOT.as_posix())
        self.assertEqual(ctx.expand("{title_id}"), "BLES12345")


if __name__ == "__main__":
    unittest.main()
