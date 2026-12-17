"""Discover what a dump needs, without hardcoding it per game.

Two tiers:

1. **Structural** (always, kit-native): ELF identity, memory layout, section
   table summary and NID candidate words. Enough to detect a wrong dump and
   to describe it.
2. **Semantic** (optional, backend-assisted): if the backend declares a
   ``discover`` stage, the kit runs it and merges its ``discovered.json``
   (jobs, modules). This is where SPURS job tables come from, because the
   reliable way to find them is the toolchain's own loader.

The result is written to ``port.discovered.toml``: generated, committed and
reviewable in a diff. It never contains the game itself.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import SCHEMA_VERSION, __version__
from .context import Context
from .elf import Elf, NID_SECTIONS, load_elf, nid_candidates
from .errors import DiscoveryError, DumpMismatch
from .tomlwrite import dumps

DISCOVERED_NAME = "port.discovered.toml"
BACKEND_DISCOVERED = "{work}/discovered.json"

INTERESTING_SECTIONS = (".text", ".rodata", ".data", ".bss", ".sceStub.text",
                        ".lib.ent.top", ".sys_proc_param", *NID_SECTIONS)

NID_OUTPUT_CAP = 128


def structural_facts(elf: Elf) -> dict[str, Any]:
    loads = elf.load_segments()
    base = min((seg.vaddr for seg in loads), default=0)
    end = max((seg.vaddr + seg.memsz for seg in loads), default=0)
    nids = nid_candidates(elf)
    sections = []
    for name in INTERESTING_SECTIONS:
        section = elf.section(name)
        if section is not None:
            sections.append({
                "name": name,
                "address": f"0x{section.addr:08x}",
                "size": section.size,
            })
    return {
        "schema": SCHEMA_VERSION,
        "elf": {
            "sha256": elf.sha256,
            "size": elf.size,
            "type": elf.segment_kind(),
            "machine": "ppc64",
            "entry": f"0x{elf.entry:016x}",
            "sections": len(elf.sections),
        },
        "memory": {
            "load_segments": len(loads),
            "base": f"0x{base:016x}",
            "end": f"0x{end:016x}",
            "virtual_size": end - base if end > base else 0,
        },
        "imports": {
            "source": "kit",
            "nid_words": len(nids),
            "candidates": [f"0x{word:08x}" for word in nids[:NID_OUTPUT_CAP]],
            "truncated": len(nids) > NID_OUTPUT_CAP,
        },
        "sections": sections,
        "jobs": [],
    }


def _merge_backend(doc: dict[str, Any], findings: dict[str, Any]) -> None:
    imports = findings.get("imports")
    if isinstance(imports, dict):
        nids = imports.get("nids")
        if isinstance(nids, list) and all(isinstance(item, str) for item in nids):
            merged_imports: dict[str, Any] = {
                "source": "backend",
                "nid_words": len(nids),
                "candidates": nids[:NID_OUTPUT_CAP],
                "truncated": len(nids) > NID_OUTPUT_CAP,
            }
            modules = imports.get("modules")
            if isinstance(modules, list) and all(isinstance(item, str) for item in modules):
                merged_imports["modules"] = sorted(set(modules))
            for key in ("named", "total"):
                if isinstance(imports.get(key), int) and not isinstance(imports.get(key), bool):
                    merged_imports[key] = imports[key]
            doc["imports"] = merged_imports
    jobs = findings.get("jobs")
    if isinstance(jobs, list):
        merged = []
        for job in jobs:
            if not isinstance(job, dict) or "name" not in job:
                raise DiscoveryError("backend discover output has a malformed job entry")
            merged.append(job)
        doc["jobs"] = merged
    modules = findings.get("modules")
    if isinstance(modules, list) and all(isinstance(item, str) for item in modules):
        doc["modules"] = {"source": "backend", "names": sorted(set(modules))}
    elif doc["imports"].get("modules"):
        doc["modules"] = {"source": "backend", "names": doc["imports"]["modules"]}


def discover(
    ctx: Context,
    *,
    allow_mismatch: bool = False,
    timeout: float | None = None,
    log=print,
) -> dict[str, Any]:
    if not ctx.elf.is_file():
        raise DiscoveryError(
            f"ELF not found: {ctx.elf}",
            "set [paths].elf in port.toml or place the decrypted EBOOT.elf there",
        )
    elf = load_elf(ctx.elf)
    expected = ctx.port.game.elf_sha256
    if expected and expected != elf.sha256 and not allow_mismatch:
        raise DumpMismatch(
            f"ELF sha256 {elf.sha256} does not match [game].elf_sha256 {expected}",
            "use the pinned dump, or update the manifest once you have confirmed the new one",
        )
    log(f"elf {elf.path.name}: {elf.segment_kind()}, {len(elf.sections)} sections, sha256 {elf.sha256[:16]}...")

    doc = structural_facts(elf)
    doc["game"] = {"name": ctx.port.name, "title_id": ctx.port.game.title_id}
    doc["discovery"] = {
        "kit_version": __version__,
        "backend": ctx.backend.name,
        "backend_version": ctx.backend.version,
    }

    # Tier 2: let the backend contribute what only its toolchain knows.
    from .stages import run_stage  # local import: stages does not need discover

    discover_stage = next((s for s in ctx.backend.stages if s.name == "discover"), None)
    if discover_stage is not None and ctx.port.overrides.get("discover", {}).get("enabled", True) is not False:
        # Discovery must reflect the current dump and job folder, so it is
        # never served from the stage cache.
        run_stage(ctx, discover_stage, timeout=timeout, force=True, log=log)
        findings_path = ctx.resolve(BACKEND_DISCOVERED)
        if findings_path.is_file():
            try:
                findings = json.loads(findings_path.read_text(encoding="utf-8"))
            except ValueError as exc:
                raise DiscoveryError(f"backend discover output is not valid JSON: {exc}") from None
            if isinstance(findings, dict):
                _merge_backend(doc, findings)
                doc["discovery"]["backend_findings"] = True

    # Optional fields with empty defaults keep the output shape stable.
    doc.setdefault("modules", {"source": "kit", "names": []})

    output = ctx.port_dir / DISCOVERED_NAME
    output.write_text(dumps(doc), encoding="utf-8")
    log(f"wrote {output}")
    return doc


def summarise(doc: dict[str, Any]) -> str:
    elf = doc.get("elf", {})
    memory = doc.get("memory", {})
    imports = doc.get("imports", {})
    jobs = doc.get("jobs", [])
    modules = doc.get("modules", {}).get("names", [])
    lines = [
        f"elf      {elf.get('type')} entry {elf.get('entry')} size {elf.get('size')} sha256 {str(elf.get('sha256', ''))[:16]}...",
        f"memory   {memory.get('load_segments')} load segments, "
        f"{memory.get('virtual_size', 0) / (1 << 20):.1f} MiB virtual ({memory.get('base')}..{memory.get('end')})",
        f"imports  {imports.get('nid_words')} distinct NID words via {imports.get('source')}",
        f"jobs     {len(jobs)}",
        f"modules  {len(modules)}",
    ]
    return "\n".join(lines)
