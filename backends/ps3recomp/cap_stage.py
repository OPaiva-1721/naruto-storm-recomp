"""Capture RSX frames from a running port (ps3recomp runtime capture protocol).

The runtime captures frames when ``RSX_CAP=<start:count:step>`` (default
``1500:1:1``) and ``RSX_CAP_DIR=<dir>`` are set: each frame is
``frame_XX/manifest.txt`` plus a ``complete`` marker. This stage owns the game
process tree through the kit's harness and stops it once every expected
``complete`` marker exists, or when the capture window runs out (what was
captured is still reported and converted, like the original port runner).

The window is ``RECOMPKIT_TIMEOUT`` (exported by the kit for timed stages)
minus a small conversion grace; without it the stage uses ``CAP_SECONDS`` /
``RUN_SECONDS`` / 130 s. The capture directory defaults to ``CAP_DIR``, then
``RECOMPKIT_CAPTURE_DIR`` (exported by ``recompkit matrix``), then
``{work}/cap``.

After the run it prints per-frame DRAW counts (also written to
``<CAP_DIR>/report.txt``), writes a machine-readable ``<CAP_DIR>/summary.json``
for the scene matrix (``ok``, ``expected``, ``captured``, ``draws``) and, on
Windows, converts ``*.bmp`` captures with ``CAP_TO_PNG`` or
``<root>/tools/port_topng.ps1`` when that script exists.

Usage: cap_stage.py <binary> <elf> <work> <root> <kit>
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

try:
    from recompkit.process import run_owned
except ImportError:  # copied backend, kit root not on sys.path yet
    run_owned = None  # resolved lazily from the <kit> argument

DEFAULT_CAP_FRAMES = "1500:1:1"
DEFAULT_WINDOW_SECONDS = 130.0
DRAW_LINE = re.compile(r"^op\d+\s+DRAW\b")
CAPTURE_TIMEOUT_GRACE = 10.0


def parse_capture_frames(spec: str) -> tuple[int, int, int]:
    parts = spec.split(":")
    if len(parts) != 3:
        raise ValueError("CAP_FRAMES requires start:count:step")
    try:
        start, count, step = (int(part) for part in parts)
    except ValueError:
        raise ValueError("CAP_FRAMES requires start:count:step") from None
    if start < 0 or count < 1 or step < 1:
        raise ValueError("CAP_FRAMES requires start>=0, count>=1, step>=1")
    return start, count, step


def capture_manifests(cap_dir: Path, spec: str) -> list[Path]:
    _start, count, _step = parse_capture_frames(spec)
    return [cap_dir / f"frame_{index:02d}" / "manifest.txt" for index in range(count)]


def draw_count(manifest: Path) -> int | None:
    try:
        text = manifest.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return sum(1 for line in text.splitlines() if DRAW_LINE.match(line))


def report_draws(manifests: list[Path], log=print) -> list[str]:
    lines: list[str] = []
    for manifest in manifests:
        count = draw_count(manifest)
        line = (f"{manifest.parent.name}: manifest missing" if count is None
                else f"{manifest.parent.name}: DRAW={count}")
        lines.append(line)
        log(line)
    return lines


def build_summary(manifests: list[Path], frames_spec: str,
                  scene: str | None = None) -> dict[str, object]:
    """Machine-readable outcome for the scene matrix (all frames complete?)."""
    frames = []
    for manifest in manifests:
        count = draw_count(manifest)
        frames.append({
            "dir": manifest.parent.name,
            "manifest": count is not None,
            "complete": manifest.with_name("complete").is_file(),
            "draw": count,
        })
    expected = len(manifests)
    captured = sum(1 for frame in frames if frame["manifest"] and frame["complete"])
    return {
        "schema": 1,
        "format": "recompkit-capture",
        "scene": scene,
        "cap_frames": frames_spec,
        "expected": expected,
        "captured": captured,
        "complete": expected > 0 and captured == expected,
        "draws": [frame["draw"] for frame in frames],
        "frames": frames,
        "ok": expected > 0 and captured == expected,
    }


def _resolve_path(raw: str, root: Path) -> Path:
    path = Path(raw.replace("{ROOT}", str(root)))
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def capture_window(env: dict[str, str]) -> float:
    """Seconds the game may run before the stage stops it and converts."""
    budget_raw = env.get("RECOMPKIT_TIMEOUT")
    if budget_raw:
        budget = float(budget_raw)
        grace = min(CAPTURE_TIMEOUT_GRACE, max(0.2, budget * 0.1))
        return max(0.05, budget - grace)
    for key in ("CAP_SECONDS", "RUN_SECONDS"):
        raw = env.get(key)
        if raw:
            return float(raw)
    return DEFAULT_WINDOW_SECONDS


def _convert(cap_dir: Path, frames: int, env: dict[str, str], root: Path) -> int:
    if os.name != "nt":
        return 0
    raw = env.get("CAP_TO_PNG")
    converter = Path(raw) if raw else root / "tools" / "port_topng.ps1"
    if not converter.is_file():
        return 0
    command = ["powershell.exe", "-NoProfile", "-File", str(converter),
               "-Directory", str(cap_dir)]
    if frames > 1:
        command += ["-FrameCount", str(frames)]
    print("converting captures to PNG:", subprocess.list2cmdline(command))
    try:
        completed = subprocess.run(command, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"cap_stage: conversion failed: {exc}", file=sys.stderr)
        return 1
    if completed.returncode != 0:
        print(f"cap_stage: converter exited {completed.returncode}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str]) -> int:
    global run_owned
    if len(argv) != 6:
        print(__doc__, file=sys.stderr)
        return 2
    binary, elf, work, root, kit_root = (Path(arg) for arg in argv[1:6])
    env = dict(os.environ)
    frames_spec = env.get("CAP_FRAMES", DEFAULT_CAP_FRAMES)
    try:
        count = parse_capture_frames(frames_spec)[1]
        window = capture_window(env)
    except ValueError as exc:
        print(f"cap_stage: {exc}", file=sys.stderr)
        return 1
    if window <= 0:
        print("cap_stage: capture window must be positive", file=sys.stderr)
        return 1

    cap_dir = (_resolve_path(env["CAP_DIR"], root) if env.get("CAP_DIR")
               else _resolve_path(env["RECOMPKIT_CAPTURE_DIR"], root)
               if env.get("RECOMPKIT_CAPTURE_DIR")
               else (work / "cap").resolve())
    hdd_dir = (_resolve_path(env["HDD0_DIR"], root) if env.get("HDD0_DIR")
               else (work / "hdd0").resolve())
    manifests = capture_manifests(cap_dir, frames_spec)
    if any(manifest.exists() for manifest in manifests):
        print(f"cap_stage: capture manifests already exist in {cap_dir}; "
              "choose another CAP_DIR", file=sys.stderr)
        return 1
    if not binary.is_file():
        print(f"cap_stage: port binary not found: {binary}", file=sys.stderr)
        return 1
    if not elf.is_file():
        print(f"cap_stage: ELF not found: {elf}", file=sys.stderr)
        return 1

    cap_dir.mkdir(parents=True, exist_ok=True)
    hdd_dir.mkdir(parents=True, exist_ok=True)
    for key in ("PS3_VFS_ROOT", "PS3_DEV_FLASH", "PAD_CONFIG"):
        if env.get(key):
            env[key] = str(_resolve_path(env[key], root))
    env["PS3_HDD0_ROOT"] = str(hdd_dir)
    env["RSX_CAP"] = frames_spec
    env["RSX_CAP_DIR"] = str(cap_dir)
    print(f"RSX_CAP={frames_spec} RSX_CAP_DIR={cap_dir}")

    runner = run_owned
    if runner is None:
        if str(kit_root) not in sys.path:
            sys.path.insert(0, str(kit_root))
        from recompkit.process import run_owned as runner

    done = [manifest.with_name("complete") for manifest in manifests]
    log_path = work / "logs" / "cap-game.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        code = runner([str(binary), str(elf)], cwd=binary.parent, env=env,
                      log_path=log_path, timeout=window, done_paths=done)
    except subprocess.TimeoutExpired:
        print(f"cap_stage: capture window ({window:g}s) elapsed; "
              "reporting what was captured")
        code = 0
    except OSError as exc:
        print(f"cap_stage: could not start the port: {exc}", file=sys.stderr)
        return 1
    if code != 0:
        print(f"cap_stage: port exited with code {code} (log: {log_path})", file=sys.stderr)
        return 1

    lines = report_draws(manifests)
    (cap_dir / "report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    summary = build_summary(manifests, frames_spec, env.get("RECOMPKIT_SCENE"))
    (cap_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n",
                                          encoding="utf-8")
    if not summary["ok"]:
        print(f"cap_stage: capture incomplete: {summary['captured']}/{summary['expected']} "
              "frame(s) complete")
    return _convert(cap_dir, count, env, root)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
