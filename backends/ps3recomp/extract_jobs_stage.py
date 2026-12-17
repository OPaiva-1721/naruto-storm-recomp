"""Materialize ELF-discovered SPURS job binaries into ``{work}/spujobs``.

Reads ``{work}/discovered.json`` (from the ``discover`` stage), slices each
job that carries an ``offset``/``size``/``sha256`` out of the ELF and verifies
its hash before writing. Existing files are only verified, never overwritten;
a dump that does not match the discovered hash is left for inspection and the
stage fails. Dump-only entries without an ELF offset are left alone.

Usage: extract_jobs_stage.py <elf> <discovered.json> <outdir>
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

_JOB_NAME = re.compile(r"^spujob_[0-9A-F]{1,16}_[0-9]+\.bin$")


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print(__doc__, file=sys.stderr)
        return 2
    elf, findings_path, out_dir = (Path(arg) for arg in argv[1:4])
    if not elf.is_file():
        print(f"extract_jobs_stage: ELF not found: {elf}", file=sys.stderr)
        return 1
    if not findings_path.is_file():
        print(f"extract_jobs_stage: findings not found: {findings_path}", file=sys.stderr)
        return 1
    try:
        findings = json.loads(findings_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"extract_jobs_stage: unreadable findings: {exc}", file=sys.stderr)
        return 1
    jobs = findings.get("jobs") if isinstance(findings, dict) else None
    if not isinstance(jobs, list):
        print("extract_jobs_stage: findings have no jobs list", file=sys.stderr)
        return 1

    with_offsets = [job for job in jobs if isinstance(job, dict)
                    and isinstance(job.get("offset"), int) and isinstance(job.get("size"), int)]
    if not with_offsets:
        print("extract_jobs_stage: no ELF-discovered jobs; nothing to extract")
        return 0

    blob = elf.read_bytes()
    written = verified = 0
    for job in with_offsets:
        name = job.get("name")
        offset = job["offset"]
        size = job["size"]
        expected = job.get("sha256")
        if not isinstance(name, str) or not _JOB_NAME.match(name):
            print(f"extract_jobs_stage: invalid job name {name!r}", file=sys.stderr)
            return 1
        if not isinstance(expected, str) or len(expected) != 64:
            print(f"extract_jobs_stage: job {name} has no sha256", file=sys.stderr)
            return 1
        if offset < 0 or size <= 0 or offset + size > len(blob):
            print(f"extract_jobs_stage: job {name} lies outside the ELF", file=sys.stderr)
            return 1
        raw = blob[offset:offset + size]
        actual = hashlib.sha256(raw).hexdigest()
        if actual != expected:
            print(f"extract_jobs_stage: ELF bytes at {offset} hashed {actual}, "
                  f"expected {expected} for {name}", file=sys.stderr)
            return 1

        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / name
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() == expected:
                verified += 1
                continue
            print(f"extract_jobs_stage: existing {target} does not match {expected}; "
                  "move it away to extract again", file=sys.stderr)
            return 1
        tmp = target.with_suffix(".bin.tmp")
        tmp.write_bytes(raw)
        os.replace(tmp, target)
        written += 1

    print(f"extract_jobs_stage: {written} written, {verified} already present")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
