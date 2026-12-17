"""Placeholder stage bodies for the synthetic backend. Writes only inside work."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    mode, work_raw = argv[1], argv[2]
    work = Path(work_raw)
    work.mkdir(parents=True, exist_ok=True)
    if mode == "discover":
        payload = b"fake spurs job payload"
        findings = {
            "jobs": [{
                "name": "spujob_FAKE_0001.bin",
                "offset": 4096,
                "size": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }],
            "modules": ["cellSpurs", "cellGcmSys"],
        }
        (work / "discovered.json").write_text(json.dumps(findings, indent=2), encoding="utf-8")
    elif mode == "lift":
        out = work / "recompiled"
        out.mkdir(parents=True, exist_ok=True)
        (out / "ppu_recomp.h").write_text("/* fake lift output */\n", encoding="utf-8")
    elif mode == "build":
        out = work / "out"
        out.mkdir(parents=True, exist_ok=True)
        (out / "game.exe").write_bytes(b"MZ fake executable\n")
    elif mode == "run":
        out = work / "run"
        out.mkdir(parents=True, exist_ok=True)
        (out / "result.txt").write_text("boot ok\n", encoding="utf-8")
    else:
        print(f"unknown mode {mode!r}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
