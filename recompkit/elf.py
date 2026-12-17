"""Minimal structural reader for PS3 ELF64 files.

Only what the kit needs to describe a dump without a backend: identity,
memory layout, section table and NID candidate words. It does not lift, does
not resolve imports and does not pretend to understand SPURS jobs -- that is
the backend's job, and the backend's findings are merged in by ``discover``.
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass
from pathlib import Path

from .errors import DiscoveryError

EM_PPC64 = 21
ET_EXEC = 2
ET_DYN = 3

PT_LOAD = 1

SHT_STRTAB = 3

#: Sections that conventionally hold 32-bit big-endian NID words on PS3.
NID_SECTIONS = (".rodata.sceNid", ".sceNid", ".rodata.sceFNID", ".sceFNID")

_HEADER = struct.Struct(">HHIQQQIHHHHHH")
_PHDR = struct.Struct(">IIQQQQQQ")
_SHDR = struct.Struct(">IIQQQQIIQQ")


@dataclass(frozen=True)
class Segment:
    kind: int
    flags: int
    offset: int
    vaddr: int
    paddr: int
    filesz: int
    memsz: int
    align: int


@dataclass(frozen=True)
class Section:
    index: int
    name: str
    kind: int
    flags: int
    addr: int
    offset: int
    size: int
    link: int
    addralign: int
    entsize: int


@dataclass(frozen=True)
class Elf:
    path: Path
    size: int
    sha256: str
    etype: int
    machine: int
    entry: int
    segments: tuple[Segment, ...]
    sections: tuple[Section, ...]

    def segment_kind(self) -> str:
        return {ET_EXEC: "exec", ET_DYN: "prx"}.get(self.etype, f"type_{self.etype}")

    def section(self, name: str) -> Section | None:
        for section in self.sections:
            if section.name == name:
                return section
        return None

    def read_section(self, section: Section, blob: bytes) -> bytes:
        end = section.offset + section.size
        if section.offset < 0 or end > len(blob):
            raise DiscoveryError(
                f"section {section.name!r} lies outside the file "
                f"(offset {section.offset}, size {section.size}, file {len(blob)})"
            )
        return blob[section.offset:end]

    def load_segments(self) -> tuple[Segment, ...]:
        return tuple(s for s in self.segments if s.kind == PT_LOAD)


def _fail(path: Path, reason: str, action: str | None = None) -> DiscoveryError:
    return DiscoveryError(f"{path.name}: {reason}", action)


def load_elf(path: Path) -> Elf:
    try:
        blob = path.read_bytes()
    except FileNotFoundError:
        raise DiscoveryError(
            f"ELF not found: {path}",
            "set [paths].elf in port.toml or place the decrypted EBOOT.elf there",
        ) from None
    except OSError as exc:
        raise DiscoveryError(f"cannot read {path}: {exc}") from None

    if len(blob) < 64:
        raise _fail(path, f"too small to be ELF64 ({len(blob)} bytes)")
    if blob[:4] != b"\x7fELF":
        raise _fail(path, "not an ELF file (bad magic)",
                    "use the decrypted EBOOT.elf, not EBOOT.BIN")
    ei_class, ei_data, ei_version = blob[4], blob[5], blob[6]
    if ei_class != 2:
        raise _fail(path, "not ELF64 (PS3 EBOOTs are 64-bit)")
    if ei_data != 2:
        raise _fail(path, "not big-endian (PS3 EBOOTs are big-endian)")
    if ei_version != 1:
        raise _fail(path, "unsupported ELF ident version")

    fields = _HEADER.unpack_from(blob, 16)
    (etype, machine, _eversion, entry, phoff, shoff, _flags, _ehsize,
     phentsize, phnum, shentsize, shnum, shstrndx) = fields

    if machine != EM_PPC64:
        raise _fail(path, f"not a PowerPC64 ELF (e_machine={machine})")

    if phnum and phentsize < _PHDR.size:
        raise _fail(path, f"bad program header entry size {phentsize}")
    if shnum and shentsize < _SHDR.size:
        raise _fail(path, f"bad section header entry size {shentsize}")

    segments: list[Segment] = []
    if phoff + phnum * phentsize > len(blob):
        raise _fail(path, "program header table lies outside the file")
    for i in range(phnum):
        values = _PHDR.unpack_from(blob, phoff + i * phentsize)
        segments.append(Segment(*values))

    raw_sections: list[tuple[int, int, int, int, int, int, int, int, int, int]] = []
    if shnum:
        if shoff + shnum * shentsize > len(blob):
            raise _fail(path, "section header table lies outside the file")
        for i in range(shnum):
            raw_sections.append(_SHDR.unpack_from(blob, shoff + i * shentsize))

    names = b""
    if raw_sections and 0 <= shstrndx < len(raw_sections):
        sh = raw_sections[shstrndx]
        start, size = sh[4], sh[5]
        if start + size <= len(blob):
            names = blob[start:start + size]

    def name_at(offset: int) -> str:
        if not names or offset >= len(names):
            return ""
        end = names.find(b"\x00", offset)
        if end < 0:
            end = len(names)
        return names[offset:end].decode("utf-8", errors="replace")

    sections: list[Section] = []
    for i, sh in enumerate(raw_sections):
        (sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size,
         sh_link, _sh_info, sh_addralign, sh_entsize) = sh
        sections.append(Section(
            index=i,
            name=name_at(sh_name),
            kind=sh_type,
            flags=sh_flags,
            addr=sh_addr,
            offset=sh_offset,
            size=sh_size,
            link=sh_link,
            addralign=sh_addralign,
            entsize=sh_entsize,
        ))

    return Elf(
        path=path,
        size=len(blob),
        sha256=hashlib.sha256(blob).hexdigest(),
        etype=etype,
        machine=machine,
        entry=entry,
        segments=tuple(segments),
        sections=tuple(sections),
    )


def nid_candidates(elf: Elf) -> tuple[int, ...]:
    """Return unique 32-bit words found in the conventional NID sections.

    This is a structural hint, not an import resolver: it tells the kit that
    the dump carries NID tables and how many distinct words they hold.
    """
    blob = elf.path.read_bytes()
    seen: list[int] = []
    known: set[int] = set()
    for section in elf.sections:
        if section.name not in NID_SECTIONS or section.kind == 8:  # 8 = SHT_NOBITS
            continue
        if section.entsize and section.entsize != 4:
            continue
        data = elf.read_section(section, blob)
        usable = len(data) - (len(data) % 4)
        for (word,) in struct.iter_unpack(">I", data[:usable]):
            if word not in known:
                known.add(word)
                seen.append(word)
    return tuple(seen)
