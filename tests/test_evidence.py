import json
import tempfile
import unittest
from pathlib import Path

from recompkit.context import make_context
from recompkit.errors import KitError
from recompkit.evidence import format_status, record
from recompkit.manifest import load_backend, load_port

from fixtures import make_workspace


def _ctx(root: Path):
    port = load_port(root, "demo")
    return make_context(root, port, load_backend(root, port.backend_name))


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        make_workspace(self.root)
        self.ctx = _ctx(self.root)

    def test_records_result_and_artifact_hash(self):
        artifact = self.root / "capture.png"
        artifact.write_bytes(b"png")
        target = record(self.ctx, "boot", "pass", artifacts=[str(artifact)], note="first frame")
        data = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(data["result"], "pass")
        self.assertEqual(data["scene"], "boot")
        self.assertEqual(data["artifacts"][0]["path"], "capture.png")
        self.assertEqual(len(data["artifacts"][0]["sha256"]), 64)
        self.assertEqual(data["elf_sha256"], self.ctx.port.game.elf_sha256)
        self.assertTrue(target.as_posix().endswith("evidence/demo/boot.json"))

    def test_rejects_unknown_scene_and_result(self):
        with self.assertRaises(KitError):
            record(self.ctx, "cutscene", "pass")
        with self.assertRaises(KitError):
            record(self.ctx, "boot", "maybe")
        with self.assertRaises(KitError):
            record(self.ctx, "boot", "pass", artifacts=[str(self.root / "missing.png")])

    def test_status_shows_last_result(self):
        record(self.ctx, "boot", "fail", note="black screen")
        text = format_status(self.root, self.ctx.port)
        self.assertIn("boot", text)
        self.assertIn("fail", text)
        self.assertIn("battle", text)
        self.assertIn("-", text)


if __name__ == "__main__":
    unittest.main()
