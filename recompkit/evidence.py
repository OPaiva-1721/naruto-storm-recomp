"""Evidence: machine-readable proof of what a port actually did.

"Works on my machine" becomes ``evidence/<game>/<scene>.json`` holding the
result, the environment and the SHA-256 of the artifacts that back the claim.
"""

from __future__ import annotations

import json
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import SCHEMA_VERSION, __version__
from .context import Context
from .errors import KitError
from .manifest import Port
from .stages import sha256_file

RESULTS = ("pass", "fail", "blocked")


def evidence_dir(root: Path, game: str) -> Path:
    return root / "evidence" / game


def record(
    ctx: Context,
    scene: str,
    result: str,
    *,
    artifacts: list[str] | tuple[str, ...] = (),
    note: str | None = None,
) -> Path:
    if result not in RESULTS:
        raise KitError(f"invalid result {result!r}", f"use one of {', '.join(RESULTS)}")
    known = {s.name for s in ctx.port.scenes}
    if known and scene not in known:
        raise KitError(f"scene {scene!r} is not declared in port.toml",
                       f"declared scenes: {', '.join(sorted(known))}")

    recorded_artifacts: list[dict[str, Any]] = []
    for raw in artifacts:
        path = Path(raw)
        if not path.is_absolute():
            path = ctx.root / path
        path = path.resolve()
        if not path.is_file():
            raise KitError(f"artifact not found: {path}")
        try:
            relative = path.relative_to(ctx.root).as_posix()
        except ValueError:
            relative = path.as_posix()  # outside the repo: keep the absolute path
        recorded_artifacts.append({
            "path": relative,
            "sha256": sha256_file(path),
            "size": path.stat().st_size,
        })

    document = {
        "schema": SCHEMA_VERSION,
        "game": ctx.port.name,
        "title_id": ctx.port.game.title_id,
        "scene": scene,
        "result": result,
        "recorded_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "kit_version": __version__,
        "backend": {"name": ctx.backend.name, "version": ctx.backend.version},
        "elf_sha256": ctx.port.game.elf_sha256,
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
        },
        "artifacts": recorded_artifacts,
        "note": note,
    }
    target = evidence_dir(ctx.root, ctx.port.name) / f"{scene}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


def load_evidence(root: Path, port: Port) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for scene in port.scenes:
        path = evidence_dir(root, port.name) / f"{scene.name}.json"
        if path.is_file():
            try:
                found[scene.name] = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
    return found


def format_status(root: Path, port: Port) -> str:
    recorded = load_evidence(root, port)
    label = port.game.title or port.game.name
    version = f" {port.game.version}" if port.game.version else ""
    lines = [f"port {port.name}  ({label}{version})",
             f"{'scene':<16} {'expect':<8} {'last':<8} {'recorded_at':<22} note"]
    for scene in port.scenes:
        entry = recorded.get(scene.name)
        last = entry.get("result", "?") if entry else "-"
        when = (entry.get("recorded_at", "") if entry else "")[:19]
        note = (entry.get("note") if entry else None) or scene.notes or ""
        lines.append(f"{scene.name:<16} {scene.expect:<8} {last:<8} {when:<22} {note}")
    return "\n".join(lines)
