"""Verification: manifest consistency, cache integrity, publication hygiene."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .context import Context
from .elf import load_elf
from .manifest import Port, load_discovered
from .stages import hash_path, load_state, sha256_file

#: Files that must never end up in a public repository.
FORBIDDEN_SUFFIXES = {".iso", ".pkg", ".self", ".sfo", ".rap", ".npd", ".sprx", ".prx", ".elf"}
FORBIDDEN_NAMES = {"eboot.bin", "eboot.elf", "dev_flash.bin"}
#: Anything bigger than this outside build/ is suspicious enough to report.
LARGE_FILE_BYTES = 32 * 1024 * 1024
#: ``game/`` is the untracked location for user-supplied dumps (see .gitignore).
SKIP_DIRS = {".git", "build", "game", "__pycache__", ".venv", "node_modules", "evidence"}


@dataclass(frozen=True)
class Finding:
    level: str  # 'ok', 'warn', 'error'
    code: str
    message: str

    def render(self) -> str:
        return f"  [{self.level:<5}] {self.code}: {self.message}"


def verify_port(ctx: Context) -> list[Finding]:
    findings: list[Finding] = []

    # 1. Manifest vs dump.
    if not ctx.elf.is_file():
        findings.append(Finding("warn", "no-dump", f"ELF not present at {ctx.elf}; skipped hash check"))
    else:
        elf = load_elf(ctx.elf)
        expected = ctx.port.game.elf_sha256
        if expected is None:
            findings.append(Finding("warn", "unpinned-dump",
                                    "port.toml has no [game].elf_sha256; run discover and pin it"))
        elif expected != elf.sha256:
            findings.append(Finding("error", "dump-mismatch",
                                    f"ELF sha256 {elf.sha256} != pinned {expected}"))
        else:
            findings.append(Finding("ok", "dump-match", f"ELF matches pinned sha256 {expected[:16]}..."))

    # 2. Discovered manifest is for this dump.
    discovered = load_discovered(ctx.port)
    if discovered is None:
        findings.append(Finding("warn", "no-discovered",
                                "port.discovered.toml missing; run `recompkit discover`"))
    else:
        recorded = discovered.get("elf", {}).get("sha256")
        if ctx.elf.is_file() and recorded and recorded != sha256_file(ctx.elf):
            findings.append(Finding("error", "stale-discovered",
                                    "port.discovered.toml describes a different ELF; re-run discover"))
        else:
            findings.append(Finding("ok", "discovered", "discovered manifest matches the dump"))

    # 3. Declared scenes exist.
    if not ctx.port.scenes:
        findings.append(Finding("warn", "no-scenes", "port.toml declares no [[scenes]] to verify"))

    return findings


def verify_state(ctx: Context) -> list[Finding]:
    findings: list[Finding] = []
    state = load_state(ctx)
    for name, entry in sorted(state.get("stages", {}).items()):
        for raw_path, recorded in sorted(entry.get("outputs", {}).items()):
            path = Path(raw_path)
            if not path.exists():
                findings.append(Finding("error", "missing-output", f"{name}: {path} is gone"))
            elif hash_path(path) != recorded:
                findings.append(Finding("error", "drift", f"{name}: {path} changed since it was produced"))
            else:
                findings.append(Finding("ok", "artifact", f"{name}: {path.name} matches recorded hash"))
    if not state.get("stages"):
        findings.append(Finding("warn", "no-state", "no stage has been run yet"))
    return findings


def audit_publication(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for current, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            path = Path(current) / name
            relative = path.relative_to(root).as_posix()
            suffix = path.suffix.lower()
            if suffix in FORBIDDEN_SUFFIXES or name.lower() in FORBIDDEN_NAMES:
                findings.append(Finding("error", "game-artifact", f"forbidden file in tree: {relative}"))
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size > LARGE_FILE_BYTES:
                findings.append(Finding("warn", "large-file", f"{relative} is {size / (1 << 20):.1f} MiB"))
    if not findings:
        findings.append(Finding("ok", "publication", "no game artifacts or oversized files found"))
    return findings


def format_findings(title: str, findings: list[Finding]) -> str:
    lines = [title]
    lines += [finding.render() for finding in findings]
    return "\n".join(lines)


def has_errors(findings: list[Finding]) -> bool:
    return any(finding.level == "error" for finding in findings)
