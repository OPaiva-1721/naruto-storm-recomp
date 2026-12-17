"""Optional Python hooks for the synthetic backend."""

from __future__ import annotations

import os
from typing import Any


def package(ctx: dict[str, Any]) -> list[str]:
    """Return a command that writes the declared package.txt output."""
    work = ctx["work"]
    script = (
        "import pathlib,sys; "
        "p=pathlib.Path(sys.argv[1]); p.mkdir(parents=True, exist_ok=True); "
        "(p/'package.txt').write_text('fake package\\n')"
    )
    return [sys_executable(), "-c", script, os.path.join(work, "out")]


def sys_executable() -> str:
    import sys

    return sys.executable
