import tempfile
import unittest
from pathlib import Path

from recompkit.context import make_context
from recompkit.manifest import load_backend, load_port
from recompkit.stages import run_stage
from recompkit.verify import (audit_publication, has_errors, verify_port,
                              verify_state)

from fixtures import make_workspace


def _ctx(root: Path):
    port = load_port(root, "demo")
    return make_context(root, port, load_backend(root, port.backend_name))


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        make_workspace(self.root)
        self.ctx = _ctx(self.root)

    def _codes(self, findings):
        return {(f.level, f.code) for f in findings}

    def test_port_matches_pinned_dump(self):
        findings = verify_port(self.ctx)
        self.assertIn(("ok", "dump-match"), self._codes(findings))
        self.assertIn(("warn", "no-discovered"), self._codes(findings))
        self.assertFalse(has_errors(findings))

    def test_mismatched_dump_is_an_error(self):
        elf = self.root / "game" / "BLES12345" / "EBOOT.elf"
        elf.write_bytes(elf.read_bytes() + b"x")
        findings = verify_port(self.ctx)
        self.assertIn(("error", "dump-mismatch"), self._codes(findings))
        self.assertTrue(has_errors(findings))

    def test_state_detects_drift_and_missing_outputs(self):
        stage = self.ctx.backend.stage("lift")
        run_stage(self.ctx, stage, log=lambda _: None)
        self.assertFalse(has_errors(verify_state(self.ctx)))
        header = self.ctx.work / "recompiled" / "ppu_recomp.h"
        header.write_text("tampered", encoding="utf-8")
        self.assertIn(("error", "drift"), self._codes(verify_state(self.ctx)))
        header.unlink()
        self.assertIn(("error", "missing-output"), self._codes(verify_state(self.ctx)))

    def test_publication_audit_flags_game_artifacts(self):
        self.assertIn(("ok", "publication"), self._codes(audit_publication(self.root)))
        (self.root / "dump.iso").write_bytes(b"not really")
        (self.root / "EBOOT.BIN").write_bytes(b"nope")
        findings = audit_publication(self.root)
        errors = [f for f in findings if f.code == "game-artifact"]
        self.assertEqual(len(errors), 2)
        self.assertTrue(has_errors(findings))

    def test_publication_audit_skips_build_tree(self):
        build = self.root / "build"
        build.mkdir()
        (build / "dump.iso").write_bytes(b"generated during a run")
        self.assertIn(("ok", "publication"), self._codes(audit_publication(self.root)))


if __name__ == "__main__":
    unittest.main()
