import tempfile
import tomllib
import unittest
from pathlib import Path

from recompkit.context import make_context
from recompkit.discover import discover
from recompkit.errors import DumpMismatch
from recompkit.manifest import load_backend, load_port

from fixtures import make_workspace


def _ctx(root: Path):
    port = load_port(root, "demo")
    return make_context(root, port, load_backend(root, port.backend_name))


class DiscoverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        make_workspace(self.root)

    def test_writes_discovered_manifest(self):
        ctx = _ctx(self.root)
        doc = discover(ctx, log=lambda _: None)
        path = ctx.port_dir / "port.discovered.toml"
        self.assertTrue(path.is_file())
        parsed = tomllib.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(parsed["elf"]["sha256"], ctx.port.game.elf_sha256)
        self.assertEqual(parsed["elf"]["type"], "exec")
        self.assertEqual(parsed["imports"]["nid_words"], 3)
        self.assertEqual(parsed["imports"]["candidates"], ["0x11111111", "0x22222222", "0x33333333"])
        self.assertEqual(len(parsed["jobs"]), 1)
        self.assertEqual(parsed["jobs"][0]["name"], "spujob_FAKE_0001.bin")
        self.assertEqual(parsed["modules"]["names"], ["cellGcmSys", "cellSpurs"])
        self.assertTrue(parsed["discovery"]["backend_findings"])

    def test_discovery_is_deterministic(self):
        discover(_ctx(self.root), log=lambda _: None)
        first = (self.root / "ports" / "demo" / "port.discovered.toml").read_bytes()
        discover(_ctx(self.root), log=lambda _: None)
        second = (self.root / "ports" / "demo" / "port.discovered.toml").read_bytes()
        self.assertEqual(first, second)

    def test_rejects_wrong_dump(self):
        elf = self.root / "game" / "BLES12345" / "EBOOT.elf"
        elf.write_bytes(elf.read_bytes() + b"changed")
        with self.assertRaises(DumpMismatch):
            discover(_ctx(self.root), log=lambda _: None)

    def test_allow_mismatch_is_explicit(self):
        elf = self.root / "game" / "BLES12345" / "EBOOT.elf"
        elf.write_bytes(elf.read_bytes() + b"changed")
        doc = discover(_ctx(self.root), allow_mismatch=True, log=lambda _: None)
        self.assertNotEqual(doc["elf"]["sha256"], _ctx(self.root).port.game.elf_sha256)

    def test_without_discover_stage_only_structural(self):
        backend_file = self.root / "backends" / "fake" / "backend.toml"
        text = backend_file.read_text(encoding="utf-8")
        start = text.index('[[stages]]\nname = "discover"')
        end = text.index('[[stages]]\nname = "lift"')
        backend_file.write_text(text[:start] + text[end:], encoding="utf-8")
        doc = discover(_ctx(self.root), log=lambda _: None)
        self.assertEqual(doc["jobs"], [])
        self.assertEqual(doc["modules"]["names"], [])
        self.assertNotIn("backend_findings", doc["discovery"])


if __name__ == "__main__":
    unittest.main()
