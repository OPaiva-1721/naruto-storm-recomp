"""Python hooks for the ps3recomp backend.

Only the stages that cannot be expressed as one static command live here:
``sdk`` (prepare/verify the pinned checkout), ``lift-spu`` (may expand to one
or two commands) and ``build`` (needs the Visual Studio environment on
Windows).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

DEFAULT_VCVARS = (
    "C:/Program Files (x86)/Microsoft Visual Studio/2022/BuildTools/"
    "VC/Auxiliary/Build/vcvars64.bat"
)


def sdk(ctx: dict[str, Any]) -> list[str]:
    """Prepare/verify ``{sdk}`` from the backend lock (idempotent)."""
    kit_root = Path(ctx.get("kit") or Path(__file__).resolve().parents[2])
    bootstrap = (
        "import sys; "
        f"sys.path.insert(0, {str(kit_root)!r}); "
        "from recompkit.sdk import main; "
        "raise SystemExit(main(sys.argv[1:]))"
    )
    lock = Path(ctx["backend"]) / "lock.json"
    return [sys.executable, "-c", bootstrap, "--apply", str(lock), str(ctx["sdk"])]


def lift_spu(ctx: dict[str, Any]) -> list[list[str]]:
    sdk = Path(ctx["sdk"])
    work = Path(ctx["work"])
    images = work / "images"
    spu = work / "spu"
    prefix = str(ctx["game"]).replace("-", "_")
    commands = [[sys.executable, str(sdk / "tools" / "build_spu_workloads.py"),
                 "--images", str(images), "--lifted", str(spu),
                 "--out", str(spu / "spu_workloads.c"),
                 "--register-fn", f"{prefix}_spu_register_all",
                 "--constructor", "--title", str(ctx["game"])]]
    jobs = work / "spujobs"
    if any(jobs.glob("spujob_*.bin")):
        commands.append([sys.executable, str(Path(ctx["root"]) / "tools" / "lift_spurs_jobs.py"),
                         "--jobs", str(jobs), "--out", str(spu),
                         "--prefix", prefix, "--sdk", str(sdk)])
    return commands


def _cmake_configure(ctx: dict[str, Any], build_dir: Path) -> list[str]:
    source_dir = ctx.get("source") or ctx["port"]
    work = Path(ctx["work"])
    return [
        "cmake", "-S", str(source_dir), "-B", str(build_dir), "-G", "Ninja",
        "-DCMAKE_BUILD_TYPE=RelWithDebInfo",
        f"-DPS3RECOMP_DIR={ctx['sdk']}",
        f"-DRECOMP_DIR={work / 'recompiled'}",
        f"-DSPU_DIR={work / 'spu'}",
        "-DPORT_BOOT_HARNESS=ON", "-DPORT_ENABLE_SPU=ON",
    ]


def build(ctx: dict[str, Any]) -> list[list[str]]:
    work = Path(ctx["work"])
    build_dir = work / "build"
    configure = _cmake_configure(ctx, build_dir)
    compile_step = ["cmake", "--build", str(build_dir), "--", "-k", "0"]
    if os.name != "nt":
        return [configure, compile_step, list(configure)]

    vcvars = ctx["env"].get("VCVARS64", DEFAULT_VCVARS) if isinstance(ctx.get("env"), dict) else DEFAULT_VCVARS
    script = build_dir / "port-build.cmd"
    build_dir.mkdir(parents=True, exist_ok=True)
    lines = ["@echo off", f'call "{vcvars}" >nul || exit /b 1']
    for command in (configure, compile_step):
        lines.append(_cmdline(command) + " || exit /b 1")
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return [["cmd.exe", "/d", "/c", str(script)]]


def _cmdline(command: list[str]) -> str:
    import subprocess

    return subprocess.list2cmdline([str(part) for part in command])
