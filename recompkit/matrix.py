"""Automated scene matrix: run the backend's capture/run stage per scene.

For every declared scene (or the selected subset) the kit runs one backend
stage -- ``cap`` if the backend declares it, else ``run`` -- in a fresh run
directory under ``{work}/matrix/<run>/<scene>/captures``. The stage receives
``RECOMPKIT_SCENE`` and ``RECOMPKIT_CAPTURE_DIR`` plus the scene's own ``env``
overrides (expanded with the usual placeholders plus ``{scene}`` and
``{captures}``).

A capture stage may write ``summary.json`` into the capture directory with a
boolean ``ok`` (and counts/details); the kit trusts it when present. Without a
summary, a ``cap`` stage passes when it produced files and a ``run`` stage
passes when it exited cleanly. Files under the capture directory become the
scene's evidence artifacts, and the run report is written to ``report.json``.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from . import SCHEMA_VERSION, __version__
from .context import Context, substitute
from .errors import KitError
from .evidence import record
from .stages import run_stage

Log = Callable[[str], None]
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _pick_stage(ctx: Context, requested: str | None) -> str:
    names = [stage.name for stage in ctx.backend.stages]
    if requested is not None:
        if requested not in names:
            raise KitError(f"backend {ctx.backend.name!r} has no stage {requested!r}",
                           f"available stages: {', '.join(names)}")
        return requested
    for candidate in ("cap", "run"):
        if candidate in names:
            return candidate
    raise KitError(f"backend {ctx.backend.name!r} has no cap or run stage for the matrix",
                   "pass --stage <name> or add a cap/run stage to backend.toml")


def _allocate_run_id(matrix_root: Path, run_id: str | None) -> str:
    if run_id is not None:
        if not RUN_ID_RE.match(run_id):
            raise KitError(f"invalid matrix run id {run_id!r}",
                           "use letters, digits, '.', '_' or '-'")
        if (matrix_root / run_id).exists():
            raise KitError(f"matrix run already exists: {matrix_root / run_id}",
                           "choose another --run-id or remove that folder")
        return run_id
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate, index = stamp, 2
    while (matrix_root / candidate).exists():
        candidate = f"{stamp}-{index}"
        index += 1
    return candidate


def _relative(ctx: Context, path: Path) -> str:
    try:
        return path.resolve().relative_to(ctx.root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _read_summary(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _verdict(expect: str, result: str) -> str:
    if expect == "pass":
        return "match" if result == "pass" else "regression"
    if expect == "fail":
        return "match" if result == "fail" else "unexpected-pass"
    if expect == "blocked":
        return "match" if result == "blocked" else "mismatch"
    return "info"


def _detail_from_summary(summary: dict[str, Any]) -> str:
    parts: list[str] = []
    if "captured" in summary and "expected" in summary:
        parts.append(f"captured {summary.get('captured')}/{summary.get('expected')} frame(s)")
    draws = summary.get("draws")
    if isinstance(draws, list) and draws:
        parts.append("DRAW " + "/".join("-" if draw is None else str(draw) for draw in draws))
    return "; ".join(parts)


def format_matrix(report: dict[str, Any], report_path: Path) -> str:
    backend = report["backend"]
    lines = [
        f"matrix {report['game']}  backend {backend['name']}  stage {report['stage']}  run {report['run']}",
        f"{'scene':<16} {'expect':<8} {'result':<8} {'verdict':<10} detail",
    ]
    for row in report["scenes"]:
        lines.append(
            f"{row['scene']:<16} {row['expect']:<8} {row['result']:<8} {row['verdict']:<10} "
            f"{row['detail'] or ''}".rstrip()
        )
    lines.append(f"report: {report_path}")
    if report["failed"]:
        lines.append("failed scenes: " + ", ".join(report["failed"]))
    return "\n".join(lines)


def run_matrix(
    ctx: Context,
    *,
    stage: str | None = None,
    scenes: Sequence[str] | None = None,
    no_record: bool = False,
    run_id: str | None = None,
    log: Log = print,
) -> dict[str, Any]:
    """Run the scene matrix, record evidence and write ``report.json``."""
    if not ctx.port.scenes:
        raise KitError("port declares no scenes", "add [[scenes]] to ports/<game>/port.toml")
    stage_name = _pick_stage(ctx, stage)
    backend_stage = ctx.backend.stage(stage_name)
    declared = {scene.name: scene for scene in ctx.port.scenes}
    if scenes:
        selected = []
        seen: set[str] = set()
        for name in scenes:
            if name not in declared:
                raise KitError(f"unknown scene {name!r}",
                               f"declared scenes: {', '.join(declared)}")
            if name not in seen:
                seen.add(name)
                selected.append(declared[name])
    else:
        selected = list(ctx.port.scenes)

    matrix_root = ctx.work / "matrix"
    rid = _allocate_run_id(matrix_root, run_id)
    run_dir = matrix_root / rid
    run_dir.mkdir(parents=True, exist_ok=True)

    rows = []
    for scene in selected:
        captures = run_dir / scene.name / "captures"
        captures.mkdir(parents=True, exist_ok=True)
        variables = {**ctx.variables(), "scene": scene.name, "captures": captures.as_posix()}
        overrides = {
            "RECOMPKIT_SCENE": scene.name,
            "RECOMPKIT_CAPTURE_DIR": captures.as_posix(),
        }
        for key, raw in scene.env.items():
            try:
                overrides[key] = substitute(raw, variables)
            except KitError as exc:
                raise KitError(f"scene {scene.name!r} env {key}: {exc.message}", exc.action) from None

        error: str | None = None
        status: str | None = None
        try:
            result = run_stage(ctx, backend_stage, env_overrides=overrides, log=log)
            status = result.get("status")
        except KitError as exc:
            status = "error"
            error = exc.render()

        summary = _read_summary(captures / "summary.json")
        artifacts = sorted(path for path in captures.rglob("*") if path.is_file())
        detail = ""
        if error is not None:
            result_name = "fail"
            detail = error.splitlines()[0]
        elif status == "skipped":
            result_name = "blocked"
            detail = "stage skipped (optional input missing)"
        else:
            if summary is not None and isinstance(summary.get("ok"), bool):
                ok = summary["ok"]
                detail = _detail_from_summary(summary) or ("ok" if ok else "capture incomplete")
            elif stage_name == "cap":
                ok = bool(artifacts)
                detail = (f"{len(artifacts)} file(s) in capture dir" if ok
                          else "capture directory is empty")
            else:
                ok = True
                detail = "stage finished"
            result_name = "pass" if ok else "fail"

        verdict = _verdict(scene.expect, result_name)
        evidence_path = None
        if not no_record:
            note = f"matrix {rid} ({stage_name})"
            if detail:
                note += f": {detail}"
            evidence_path = record(ctx, scene.name, result_name,
                                   artifacts=[str(path) for path in artifacts], note=note)
        rows.append({
            "scene": scene.name,
            "expect": scene.expect,
            "result": result_name,
            "verdict": verdict,
            "failed": result_name == "fail" or verdict in ("regression", "mismatch"),
            "stage_status": status,
            "detail": detail,
            "captures": _relative(ctx, captures),
            "artifacts": [_relative(ctx, path) for path in artifacts],
            "summary": summary,
            "error": error,
            "evidence": _relative(ctx, evidence_path) if evidence_path else None,
        })

    report = {
        "schema": SCHEMA_VERSION,
        "format": "recompkit-matrix",
        "kit_version": __version__,
        "game": ctx.port.name,
        "title_id": ctx.port.game.title_id,
        "backend": {"name": ctx.backend.name, "version": ctx.backend.version},
        "stage": stage_name,
        "run": rid,
        "recorded": not no_record,
        "scenes": rows,
        "failed": [row["scene"] for row in rows if row["failed"]],
    }
    report_path = run_dir / "report.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    log(format_matrix(report, report_path))
    return {"report": report, "path": report_path, "failed": list(report["failed"])}
