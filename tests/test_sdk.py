"""SDK preparation: pinned clone + sha256-checked patch + tree hash.

Every test builds a tiny local git repository, so no network or real SDK is
needed.
"""

import contextlib
import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from recompkit.errors import KitError
from recompkit.sdk import load_lock, main, prepare, verify_sdk


def git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True,
    )
    if completed.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {completed.stderr.strip()}")
    return completed.stdout.strip()


def git_bytes(repo: Path, *args: str) -> bytes:
    completed = subprocess.run(["git", *args], cwd=str(repo), capture_output=True)
    if completed.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {completed.stderr!r}")
    return completed.stdout


class SdkPrepareTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

        self.upstream = self.dir / "upstream"
        self.upstream.mkdir()
        git(self.upstream, "init", "-q", "-b", "main")
        git(self.upstream, "config", "user.name", "test")
        git(self.upstream, "config", "user.email", "test@example.com")
        (self.upstream / "hello.txt").write_bytes(b"one\ntwo\n")
        (self.upstream / "tools").mkdir()
        (self.upstream / "tools" / "tool.py").write_bytes(b"print('old')\n")
        git(self.upstream, "add", "-A")
        git(self.upstream, "commit", "-q", "-m", "base")
        self.base = git(self.upstream, "rev-parse", "HEAD")

        (self.upstream / "hello.txt").write_bytes(b"one\npatched\n")
        (self.upstream / "tools" / "tool.py").write_bytes(b"print('new')\n")
        git(self.upstream, "add", "-A")
        git(self.upstream, "commit", "-q", "-m", "patched")
        self.expected_tree = git(self.upstream, "rev-parse", "HEAD^{tree}")
        self.patch_bytes = git_bytes(self.upstream, "diff", self.base, "HEAD")

        self.backend = self.dir / "backend"
        self.backend.mkdir()
        self.patch = self.backend / "sdk.patch"
        self.patch.write_bytes(self.patch_bytes)
        self.patch_sha = hashlib.sha256(self.patch_bytes).hexdigest()
        self.lock_path = self.write_lock()

    def write_lock(self, *, name: str = "lock.json", **overrides) -> Path:
        doc = {
            "upstream": self.upstream.as_posix(),
            "base": self.base,
            "patch": "sdk.patch",
            "sha256": self.patch_sha,
            "expected_tree": self.expected_tree,
        }
        doc.update(overrides)
        path = self.backend / name
        path.write_text(json.dumps(doc), encoding="utf-8")
        return path

    def test_prepare_clones_applies_patch_and_verifies(self):
        lock = load_lock(self.lock_path)
        dest = self.dir / "sdk"
        messages: list[str] = []
        self.assertEqual(prepare(dest, lock, log=messages.append), "prepared")
        self.assertEqual((dest / "hello.txt").read_bytes(), b"one\npatched\n")
        self.assertEqual((dest / "tools" / "tool.py").read_bytes(), b"print('new')\n")
        self.assertNotIn(b"\r\n", (dest / "hello.txt").read_bytes())
        self.assertEqual(git(dest, "rev-parse", "HEAD"), self.base)
        self.assertTrue(verify_sdk(dest, lock))
        self.assertEqual(list(self.dir.glob(".sdk-staging-*")), [])

        self.assertEqual(prepare(dest, lock, log=messages.append), "verified")
        self.assertTrue(any("sdk ok" in line for line in messages))

    def test_tampered_patch_is_rejected_before_clone(self):
        self.patch.write_bytes(self.patch_bytes + b"\n# tampered\n")
        lock = load_lock(self.lock_path)
        dest = self.dir / "sdk"
        messages: list[str] = []
        with self.assertRaises(KitError) as ctx:
            prepare(dest, lock, log=messages.append)
        self.assertIn("patch sha256", ctx.exception.message)
        self.assertFalse(dest.exists())
        self.assertEqual(list(self.dir.glob(".sdk-staging-*")), [])
        self.assertFalse(any(line.startswith("cloning") for line in messages))

    def test_wrong_expected_tree_is_rejected_and_cleaned_up(self):
        lock = load_lock(self.write_lock(name="wrong.json", expected_tree="0" * 40))
        dest = self.dir / "sdk"
        with self.assertRaises(KitError) as ctx:
            prepare(dest, lock, log=lambda _: None)
        self.assertIn("does not match expected_tree", ctx.exception.message)
        self.assertFalse(dest.exists())
        self.assertEqual(list(self.dir.glob(".sdk-staging-*")), [])

    def test_patch_that_does_not_apply_reports_git_step(self):
        self.upstream.joinpath("hello.txt").write_bytes(b"unrelated\n")
        # base commit is still checked out; rewrite the patch against nothing.
        lock = load_lock(self.write_lock(
            name="nope.json",
            sha256=hashlib.sha256(b"not a real patch\n").hexdigest(),
        ))
        self.patch.write_bytes(b"not a real patch\n")
        dest = self.dir / "sdk"
        with self.assertRaises(KitError) as ctx:
            prepare(dest, lock, log=lambda _: None)
        self.assertIn("apply --check", ctx.exception.message)
        self.assertFalse(dest.exists())
        self.assertEqual(list(self.dir.glob(".sdk-staging-*")), [])

    def test_existing_mismatched_directory_is_left_untouched(self):
        dest = self.dir / "sdk"
        dest.mkdir()
        marker = dest / "notes.txt"
        marker.write_text("keep me", encoding="utf-8")
        lock = load_lock(self.lock_path)
        with self.assertRaises(KitError) as ctx:
            prepare(dest, lock, log=lambda _: None)
        self.assertIn("existing SDK", ctx.exception.message)
        self.assertTrue(marker.is_file())
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep me")
        self.assertEqual(list(self.dir.glob(".sdk-staging-*")), [])

    def test_existing_checkout_with_local_change_is_not_reset(self):
        lock = load_lock(self.lock_path)
        dest = self.dir / "sdk"
        prepare(dest, lock, log=lambda _: None)
        (dest / "hello.txt").write_bytes(b"local edit\n")
        with self.assertRaises(KitError):
            prepare(dest, lock, log=lambda _: None)
        self.assertEqual((dest / "hello.txt").read_bytes(), b"local edit\n")

    def test_lock_validation_errors(self):
        cases = {
            "missing-patch": {"patch": "absent.patch"},
            "no-sha": {"sha256": None},
            "no-tree": {"expected_tree": None},
            "bad-sha": {"sha256": "ABC"},
            "bad-tree": {"expected_tree": "xyz"},
        }
        for name, overrides in cases.items():
            with self.subTest(name):
                doc = {
                    "upstream": self.upstream.as_posix(),
                    "base": self.base,
                    "patch": "sdk.patch",
                    "sha256": self.patch_sha,
                    "expected_tree": self.expected_tree,
                }
                doc.update(overrides)
                path = self.backend / f"{name}.json"
                path.write_text(json.dumps(doc), encoding="utf-8")
                with self.assertRaises(KitError):
                    load_lock(path)

    def test_cli_reports_success_and_failure(self):
        dest = self.dir / "sdk-cli"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["--apply", str(self.lock_path), str(dest)]), 0)
        self.assertTrue(verify_sdk(dest, load_lock(self.lock_path)))

        (dest / "hello.txt").write_bytes(b"corrupt\n")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(main(["--apply", str(self.lock_path), str(dest)]), 1)
        self.assertIn("existing SDK", err.getvalue())


if __name__ == "__main__":
    unittest.main()
