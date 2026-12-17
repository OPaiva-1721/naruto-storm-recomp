"""Prepare a pinned SDK checkout: clone, apply a pinned patch, verify the tree.

Mirrors the discipline of the Naruto installer:

* the patch file is checked by SHA-256 before anything runs;
* work happens in a staging directory; the destination only appears after
  ``git write-tree`` equals ``expected_tree``;
* an existing destination is verified, never silently reset or deleted.

``lock.json`` fields::

    upstream       clone URL or local path of the SDK repository
    base           commit to detach at
    patch          optional, path relative to the lock file
    sha256         required with patch: hash of the patch file
    expected_tree  required with patch: git tree hash after applying it

Usage: python -m recompkit.sdk --apply <lock.json> <destination>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .errors import KitError

_SHA1 = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class SdkLock:
    upstream: str
    base: str
    expected_tree: str | None
    patch: Path | None
    sha256: str | None
    lock_path: Path


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def load_lock(lock_path: Path) -> SdkLock:
    try:
        doc = json.loads(lock_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise KitError(f"SDK lock not found: {lock_path}") from None
    except (OSError, ValueError) as exc:
        raise KitError(f"SDK lock {lock_path} is unreadable: {exc}") from None
    if not isinstance(doc, dict):
        raise KitError(f"SDK lock {lock_path} must be a JSON object")

    upstream = doc.get("upstream")
    if not isinstance(upstream, str) or not upstream:
        raise KitError(f"SDK lock {lock_path}: missing `upstream`")
    base = doc.get("base")
    if not isinstance(base, str) or not base:
        raise KitError(f"SDK lock {lock_path}: missing `base` commit")
    expected_tree = doc.get("expected_tree")
    if expected_tree is not None and (not isinstance(expected_tree, str) or not _SHA1.match(expected_tree)):
        raise KitError(f"SDK lock {lock_path}: `expected_tree` must be a 40-hex git tree hash")
    sha256 = doc.get("sha256")
    if sha256 is not None and (not isinstance(sha256, str) or not _SHA256.match(sha256)):
        raise KitError(f"SDK lock {lock_path}: `sha256` must be 64 lowercase hex characters")

    patch_value = doc.get("patch")
    patch: Path | None = None
    if patch_value is not None:
        if not isinstance(patch_value, str) or not patch_value:
            raise KitError(f"SDK lock {lock_path}: `patch` must be a path string")
        patch = Path(patch_value)
        if not patch.is_absolute():
            patch = (lock_path.parent / patch).resolve()
        if not patch.is_file():
            raise KitError(f"SDK lock {lock_path}: patch file not found at {patch}")
        if sha256 is None:
            raise KitError(f"SDK lock {lock_path}: `sha256` is required when `patch` is set")
        if expected_tree is None:
            raise KitError(f"SDK lock {lock_path}: `expected_tree` is required when `patch` is set")

    return SdkLock(upstream=upstream, base=base, expected_tree=expected_tree,
                   patch=patch, sha256=sha256, lock_path=lock_path)


def _remove_tree(path: Path) -> None:
    """Best-effort removal that also clears read-only bits git sets on Windows."""
    if not path.exists():
        return

    def handle(func, target, _exc) -> None:
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except OSError:
            pass

    shutil.rmtree(path, onexc=handle)


def _git(arguments: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    command = ["git", *arguments]
    try:
        return subprocess.run(command, cwd=str(cwd) if cwd else None,
                              capture_output=True, text=True)
    except FileNotFoundError:
        raise KitError("git not found on PATH", "install Git and reopen the shell") from None


def _checked(arguments: list[str], *, what: str) -> subprocess.CompletedProcess[str]:
    completed = _git(arguments)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip().splitlines()
        tail = " | ".join(detail[-2:]) if detail else f"exit {completed.returncode}"
        raise KitError(f"git {what} failed: {tail}")
    return completed


def tree_hash(repo: Path) -> str | None:
    """Return the index tree hash of ``repo`` or None when it is not a work tree."""
    if not (repo / ".git").exists():
        return None
    completed = _git(["write-tree"], cwd=repo)
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def verify_sdk(sdk_dir: Path, lock: SdkLock) -> bool:
    """True when ``sdk_dir`` is a clean checkout whose tree matches the lock."""
    if not sdk_dir.is_dir():
        return False
    tree = tree_hash(sdk_dir)
    if tree is None:
        return False
    if lock.expected_tree is not None and tree != lock.expected_tree:
        return False
    diff = _git(["diff", "--quiet"], cwd=sdk_dir)
    return diff.returncode == 0


def prepare(
    sdk_dir: Path,
    lock: SdkLock,
    *,
    log: Callable[[str], None] = print,
) -> str:
    """Ensure ``sdk_dir`` is the SDK pinned by ``lock``.

    Returns ``"verified"`` when a matching checkout already existed or
    ``"prepared"`` after a fresh clone/patch. Raises ``KitError`` otherwise,
    leaving a non-matching existing directory untouched for inspection.
    """
    sdk_dir = sdk_dir.resolve()
    if sdk_dir.exists():
        if verify_sdk(sdk_dir, lock):
            log(f"sdk ok: {sdk_dir} matches tree {lock.expected_tree or '(no tree pin)'}")
            return "verified"
        raise KitError(
            f"existing SDK at {sdk_dir} does not match the lock",
            "keep it for inspection and choose a new destination, or remove it yourself",
        )

    if lock.patch is not None:
        actual = _file_sha256(lock.patch)
        if actual != lock.sha256:
            raise KitError(
                f"patch sha256 {actual} does not match lock {lock.sha256}",
                f"restore the pinned patch at {lock.patch}",
            )

    sdk_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = sdk_dir.parent / f".sdk-staging-{uuid.uuid4().hex[:8]}"
    try:
        log(f"cloning {lock.upstream} -> {staging.name}")
        _checked(["clone", "--no-checkout", lock.upstream, str(staging)], what="clone")
        # Keep patched line endings byte-identical on Windows checkouts so the
        # tree hash below matches what the lock was computed from.
        _checked(["-C", str(staging), "config", "core.autocrlf", "false"], what="config")
        _checked(["-C", str(staging), "checkout", "--detach", lock.base], what="checkout")
        if lock.patch is not None:
            _checked(["-C", str(staging), "apply", "--check", str(lock.patch)], what="apply --check")
            _checked(["-C", str(staging), "apply", str(lock.patch)], what="apply")
        _checked(["-C", str(staging), "add", "-A"], what="add")
        tree = _checked(["-C", str(staging), "write-tree"], what="write-tree").stdout.strip()
        if lock.expected_tree is not None and tree != lock.expected_tree:
            raise KitError(
                f"patched tree {tree} does not match expected_tree {lock.expected_tree}",
                "the upstream commit or the patch diverged from the lock; do not use this tree",
            )
        staging.rename(sdk_dir)
    except Exception:
        _remove_tree(staging)
        raise

    log(f"sdk prepared: {sdk_dir} tree {lock.expected_tree or '(no tree pin)'}")
    return "prepared"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="recompkit.sdk", description=__doc__)
    parser.add_argument("--apply", nargs=2, metavar=("LOCK", "DEST"), required=True,
                        help="prepare the SDK described by LOCK at DEST")
    args = parser.parse_args(argv)
    try:
        lock = load_lock(Path(args.apply[0]).resolve())
        prepare(Path(args.apply[1]), lock)
    except KitError as exc:
        print(exc.render(), file=sys.stderr)
        return exc.exit_code
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
