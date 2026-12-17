"""Backend-side discovery for ps3recomp.

Runs the SDK's own ``gen_imports.py`` -- the tool that walks
``sys_proc_prx_param`` and the ``.lib.stub`` tables through ``elf_parser`` --
and turns its output into the neutral ``discovered.json`` the kit merges:

* ``imports``: distinct NID words + library names (real import resolution,
  not a string scan);
* ``modules``: the same library names, sorted;
* ``jobs``: SPURS job binaries found in the ELF through their
  ``CellSpursJobHeader`` descriptors (offset + size + sha256), reconciled with
  any binaries already collected at runtime in ``{work}/spujobs``.

Usage: discover_stage.py <elf> <sdk> <work>
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from elf_jobs import scan_jobs


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print(__doc__, file=sys.stderr)
        return 2
    elf, sdk, work = (Path(arg) for arg in argv[1:4])
    tool = sdk / "tools" / "gen_imports.py"
    if not elf.is_file():
        print(f"discover_stage: ELF not found: {elf}", file=sys.stderr)
        return 1
    if not tool.is_file():
        print(f"discover_stage: missing SDK tool {tool}", file=sys.stderr)
        return 1

    out_dir = work / "discovered"
    out_dir.mkdir(parents=True, exist_ok=True)
    imports_json = out_dir / "imports.json"
    completed = subprocess.run(
        [sys.executable, str(tool), str(elf), "-o", str(imports_json)],
        capture_output=True, text=True,
    )
    if completed.returncode != 0:
        sys.stderr.write(completed.stdout)
        sys.stderr.write(completed.stderr)
        print(f"discover_stage: gen_imports.py exited {completed.returncode}", file=sys.stderr)
        return 1
    if completed.stdout:
        sys.stdout.write(completed.stdout)

    entries = []
    if imports_json.is_file():
        try:
            loaded = json.loads(imports_json.read_text(encoding="utf-8"))
        except ValueError as exc:
            print(f"discover_stage: imports output is not valid JSON: {exc}", file=sys.stderr)
            return 1
        if isinstance(loaded, list):
            entries = [item for item in loaded if isinstance(item, dict)]

    nids = sorted({str(item["nid"]).upper() for item in entries if "nid" in item})
    modules = sorted({str(item["lib"]) for item in entries if "lib" in item})
    named = sum(1 for item in entries if "name" in item)

    try:
        elf_jobs = scan_jobs(elf.read_bytes())
    except (OSError, ValueError) as exc:
        print(f"discover_stage: ELF job scan failed: {exc}", file=sys.stderr)
        return 1
    elf_shas = {str(item["sha256"]) for item in elf_jobs}

    dumped: dict[str, str] = {}
    jobs_dir = work / "spujobs"
    if jobs_dir.is_dir():
        for job in sorted(jobs_dir.glob("spujob_*.bin")):
            raw = job.read_bytes()
            dumped.setdefault(hashlib.sha256(raw).hexdigest(), job.name)

    jobs: list[dict[str, object]] = []
    for item in elf_jobs:
        entry = dict(item)
        if entry["sha256"] in dumped:
            entry["dumped"] = True
        jobs.append(entry)
    for sha, name in sorted(dumped.items()):
        if sha in elf_shas:
            continue
        raw = (jobs_dir / name).read_bytes()
        jobs.append({
            "name": name,
            "size": len(raw),
            "sha256": sha,
            "source": "runtime-dump",
        })

    findings = {
        "imports": {
            "nids": nids,
            "modules": modules,
            "named": named,
            "total": len(entries),
        },
        "modules": modules,
        "jobs": jobs,
    }
    (work / "discovered.json").write_text(
        json.dumps(findings, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    from_elf = sum(1 for job in jobs if job.get("source") == "elf")
    print(f"discover: {len(modules)} modules, {len(nids)} NIDs "
          f"({named}/{len(entries)} named), {len(jobs)} jobs "
          f"({from_elf} from ELF, {len(jobs) - from_elf} dump-only)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
