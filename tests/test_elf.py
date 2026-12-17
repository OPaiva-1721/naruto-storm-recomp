import tempfile
import unittest
from pathlib import Path

from recompkit.elf import load_elf, nid_candidates
from recompkit.errors import DiscoveryError

from fixtures import build_elf


class ElfTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_reads_synthetic_elf(self):
        path = build_elf(self.dir / "EBOOT.elf")
        elf = load_elf(path)
        self.assertEqual(elf.segment_kind(), "exec")
        self.assertEqual(elf.machine, 21)
        self.assertEqual(elf.entry, 0x00100000)
        self.assertEqual(len(elf.sections), 4)
        self.assertEqual([s.name for s in elf.sections][1:], [".text", ".rodata.sceNid", ".shstrtab"])
        self.assertEqual(len(elf.load_segments()), 2)
        self.assertEqual(len(elf.sha256), 64)

    def test_nid_candidates_deduplicated_in_order(self):
        path = build_elf(self.dir / "EBOOT.elf")
        self.assertEqual(nid_candidates(load_elf(path)),
                         (0x11111111, 0x22222222, 0x33333333))

    def test_rejects_bad_magic(self):
        path = self.dir / "bad.elf"
        path.write_bytes(b"NOTELF" + b"\x00" * 200)
        with self.assertRaises(DiscoveryError) as ctx:
            load_elf(path)
        self.assertIn("EBOOT", ctx.exception.action or "")

    def test_rejects_32bit(self):
        path = build_elf(self.dir / "EBOOT.elf", elf_class=1)
        with self.assertRaises(DiscoveryError) as ctx:
            load_elf(path)
        self.assertIn("64-bit", ctx.exception.message)

    def test_rejects_non_ppc64(self):
        path = build_elf(self.dir / "EBOOT.elf", machine=3)
        with self.assertRaises(DiscoveryError):
            load_elf(path)

    def test_missing_file_is_actionable(self):
        with self.assertRaises(DiscoveryError) as ctx:
            load_elf(self.dir / "nope.elf")
        self.assertIsNotNone(ctx.exception.action)


if __name__ == "__main__":
    unittest.main()
