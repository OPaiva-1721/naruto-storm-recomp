"""Release packaging: a deterministic bundle from manifest + backend + build.

``recompkit package <game>`` collects the built port artifacts declared by the
port manifest, derives installer metadata from the manifest, backend lock,
discovered facts and recorded evidence, and writes it under
``{work}/package/`` both as a directory and as a reproducible zip.

The kit produces the *release bundle*; the installer (the Naruto Setup, a
script, another GUI) is a separate product that consumes it. No timestamps
enter the bundle, payload entries are sorted and zip metadata is fixed, so the
same inputs always produce the same bytes.
"""

from __future__ import annotations

import fnmatch
import glob
import hashlib
import json
import os
import shutil
import zipfile
from pathlib import Path
from typing import Any, Callable

from . import SCHEMA_VERSION, __version__
from .context import Context
from .errors import KitError
from .evidence import load_evidence
from .manifest import load_discovered
from .stages import sha256_file
from .verify import FORBIDDEN_NAMES, FORBIDDEN_SUFFIXES

Log = Callable[[str], None]
ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)
RELEASE_FORMAT = "recompkit-release"


def _forbidden(path: Path) -> bool:
    return path.suffix.lower() in FORBIDDEN_SUFFIXES or path.name.lower() in FORBIDDEN_NAMES


def _archive_path(ctx: Context, source: Path) -> str:
    try:
        return source.relative_to(ctx.root.resolve()).as_posix()
    except ValueError:
        return f"external/{source.name}"


def collect_payload(ctx: Context) -> list[tuple[Path, str]]:
    """Resolve the files to ship: the port binary plus ``[package].include``.

    Returns ``(source path, archive path)`` sorted by archive path. Forbidden
    game artifacts are rejected and a pattern that matches nothing is an error
    (a typo must not silently produce an incomplete bundle).
    """
    binary = Path(ctx.variables()["binary"])
    if not binary.is_file():
        raise KitError(
            f"port binary not found: {binary}",
            f"run `recompkit stage {ctx.port.name} build` before packaging",
        )
    if _forbidden(binary):
        raise KitError(
            f"refusing to package forbidden game artifact: {binary}",
            "package the built port executable, not a dump file",
        )

    entries: dict[str, Path] = {}

    def add(source: Path, archive_path: str, origin: str) -> None:
        resolved = source.resolve()
        existing = entries.get(archive_path)
        if existing is not None:
            if existing == resolved:
                return
            raise KitError(
                f"package collision: {origin} and {existing} both map to {archive_path}",
                "adjust [package].include or rename one of the files",
            )
        entries[archive_path] = resolved

    add(binary, binary.name, "binary executable")
    patterns = [ctx.expand(raw) for raw in ctx.port.package.exclude]

    def excluded(source: Path, archive_path: str) -> bool:
        return any(
            fnmatch.fnmatchcase(candidate, pattern)
            for pattern in patterns
            for candidate in (archive_path, source.name)
        )

    for raw in ctx.port.package.include:
        pattern = ctx.expand(raw)
        if not os.path.isabs(pattern):
            pattern = str(ctx.root / pattern)
        matches = sorted(Path(match) for match in glob.glob(pattern, recursive=True))
        if not matches:
            raise KitError(
                f"[package].include matched nothing: {raw}",
                "fix the path/glob or remove it from port.toml",
            )
        for match in matches:
            files = (sorted(p for p in match.rglob("*") if p.is_file())
                     if match.is_dir() else [match])
            for source in files:
                source = source.resolve()
                archive_path = _archive_path(ctx, source)
                if excluded(source, archive_path):
                    continue
                if _forbidden(source):
                    raise KitError(
                        f"refusing to package forbidden game artifact: {source}",
                        "remove it from [package].include or add it to [package].exclude",
                    )
                add(source, archive_path, raw)

    return [(path, archive) for archive, path in sorted(entries.items())]


def release_document(
    ctx: Context,
    payload: list[tuple[Path, str]],
) -> dict[str, Any]:
    """Installer-facing metadata derived from manifest, backend, discovery, evidence."""
    discovered_path = ctx.port_dir / "port.discovered.toml"
    discovered = load_discovered(ctx.port)
    discovered_info = None
    if discovered_path.is_file():
        doc = discovered or {}
        modules_doc = doc.get("modules", {})
        modules = modules_doc.get("names", []) if isinstance(modules_doc, dict) else []
        discovered_info = {
            "sha256": sha256_file(discovered_path),
            "jobs": len(doc.get("jobs", [])),
            "modules": sorted(str(name) for name in modules),
        }

    lock_info = None
    if ctx.backend.lock:
        lock_path = ctx.backend_dir / ctx.backend.lock
        if lock_path.is_file():
            lock_info = {"file": ctx.backend.lock, "sha256": sha256_file(lock_path)}

    recorded = load_evidence(ctx.root, ctx.port)
    scenes = []
    for scene in ctx.port.scenes:
        entry = recorded.get(scene.name) or {}
        scenes.append({
            "name": scene.name,
            "expect": scene.expect,
            "result": entry.get("result"),
            "recorded_at": entry.get("recorded_at"),
        })

    binary = Path(ctx.variables()["binary"])
    return {
        "schema": SCHEMA_VERSION,
        "format": RELEASE_FORMAT,
        "kit_version": __version__,
        "game": {
            "name": ctx.port.name,
            "title": ctx.port.game.title,
            "title_id": ctx.port.game.title_id,
            "version": ctx.port.game.version,
            "elf_sha256": ctx.port.game.elf_sha256,
        },
        "backend": {
            "name": ctx.backend.name,
            "version": ctx.backend.version,
            "lock": lock_info,
        },
        "executable": binary.name,
        "min_free_bytes": ctx.port.package.min_free_bytes,
        "payload": [
            {"path": archive, "sha256": sha256_file(source), "size": source.stat().st_size}
            for source, archive in payload
        ],
        "discovered": discovered_info,
        "scenes": scenes,
    }


def bundle_files(
    payload: list[tuple[Path, str]],
    release: dict[str, Any],
) -> dict[str, bytes]:
    """Archive-relative path -> bytes for release.json, payload/* and SHA256SUMS."""
    files: dict[str, bytes] = {
        "release.json": (json.dumps(release, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
    }
    for source, archive in payload:
        files[f"payload/{archive}"] = source.read_bytes()
    sums = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n"
        for name, data in sorted(files.items())
    )
    files["SHA256SUMS"] = sums.encode("utf-8")
    return files


def write_bundle(dest: Path, files: dict[str, bytes]) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    for name, data in sorted(files.items()):
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def write_zip(zip_path: Path, files: dict[str, bytes]) -> None:
    """Deterministic zip: sorted entries, fixed timestamps/permissions, UNIX host id."""
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = zip_path.with_name(zip_path.name + ".tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=ZIP_EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o644 << 16
            archive.writestr(info, files[name])
    os.replace(tmp, zip_path)


def package(ctx: Context, *, log: Log = print) -> dict[str, Any]:
    """Build the release bundle under ``{work}/package/``; returns a summary."""
    payload = collect_payload(ctx)
    release = release_document(ctx, payload)
    files = bundle_files(payload, release)
    package_dir = ctx.work / "package"
    base = f"{ctx.port.name}-{ctx.port.game.title_id}"
    out_dir = package_dir / base
    zip_path = package_dir / f"{base}.zip"
    write_bundle(out_dir, files)
    write_zip(zip_path, files)
    digest = sha256_file(zip_path)
    log(f"packaged {len(payload)} payload file(s) -> {zip_path}")
    log(f"sha256 {digest}")
    return {"path": zip_path, "directory": out_dir, "sha256": digest,
            "payload": [archive for _, archive in payload]}
