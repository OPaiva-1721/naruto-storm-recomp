"""Locate SPURS job binaries inside a PPU ELF through their job descriptors.

The layout is the one the ps3recomp runtime reads (runtime/spu/spurs_job.c and
libs/spurs/cellSpurs.c). A job descriptor starts with a 48-byte big-endian
``CellSpursJobHeader``::

    0x00  be u64  eaBinary          (low 3 bits are flags)
    0x08  be u16  sizeBinary        (bytes >> 4)
    0x0A  be u16  sizeDmaList       (bytes, multiple of 8)
    0x10  be u32  useInOutBuffer    (0 or 1)
    0x14  be u32  sizeInOrInOut
    0x18  be u32  sizeOut
    0x1C  be u16  sizeStack         (quadwords)
    0x1E  be u16  sizeScratch       (quadwords)
    0x24  be u32  sizeCacheDmaList  (bytes, at most four 8-byte entries)
    0x2C  u8      jobType

Only headers whose referenced binary lies entirely in a file-backed PT_LOAD,
whose sizes fit an SPU local store and whose alignment fields are sane are
accepted. The result is a list of plain dictionaries the discover stage can
merge: name, size, sha256, offset (file offset of the binary), ea and source.
"""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

JH_SIZE = 0x30
SPU_LS_SIZE = 256 * 1024
MAX_JOB_MEMORY = 0x3A000  # 234 KB, the job memory limit the runtime cites


def fnv1a64(data: bytes) -> int:
    """Fingerprint used by ps3recomp's SPU_DUMP_MISS naming."""
    value = 1469598103934665603
    for byte in data:
        value = ((value ^ byte) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return value


def _align1024(value: int) -> int:
    return (value + 1023) & ~1023


def _segments(data: bytes) -> list[tuple[int, int, int]]:
    """(file_offset, vaddr, filesz) for each file-backed PT_LOAD."""
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 2:
        raise ValueError("not an ELF64 big-endian file")
    phoff = struct.unpack_from(">Q", data, 0x20)[0]
    phentsize = struct.unpack_from(">H", data, 0x36)[0]
    phnum = struct.unpack_from(">H", data, 0x38)[0]
    if phentsize < 56 or phoff + phnum * phentsize > len(data):
        raise ValueError("program header table lies outside the file")
    loads = []
    for index in range(phnum):
        base = phoff + index * phentsize
        p_type = struct.unpack_from(">I", data, base)[0]
        if p_type != 1:  # PT_LOAD
            continue
        p_offset = struct.unpack_from(">Q", data, base + 8)[0]
        p_vaddr = struct.unpack_from(">Q", data, base + 16)[0]
        p_filesz = struct.unpack_from(">Q", data, base + 32)[0]
        if p_filesz and p_offset + p_filesz <= len(data):
            loads.append((p_offset, p_vaddr, p_filesz))
    return loads


def _map_ea(ea: int, size: int, loads: list[tuple[int, int, int]]) -> int | None:
    for offset, vaddr, filesz in loads:
        if vaddr <= ea and ea + size <= vaddr + filesz:
            return offset + (ea - vaddr)
    return None


def scan_jobs(blob: bytes) -> list[dict[str, object]]:
    """Return jobs referenced by plausible CellSpursJobHeader descriptors."""
    loads = _segments(blob)
    found: dict[str, dict[str, object]] = {}
    for seg_offset, _vaddr, seg_size in loads:
        end = seg_offset + seg_size
        start = (seg_offset + 3) & ~3
        for pos in range(start, end - JH_SIZE + 1, 4):
            units = struct.unpack_from(">H", blob, pos + 0x08)[0]
            if not 1 <= units <= 0x4000:
                continue
            size_bin = units << 4
            if size_bin > MAX_JOB_MEMORY:
                continue
            use_io = struct.unpack_from(">I", blob, pos + 0x10)[0]
            if use_io > 1:
                continue
            if blob[pos + 0x2C] > 3:  # jobType
                continue
            size_cache = struct.unpack_from(">I", blob, pos + 0x24)[0]
            if size_cache % 8 or size_cache > 32:
                continue
            size_dma = struct.unpack_from(">H", blob, pos + 0x0A)[0]
            if size_dma % 8 or size_dma > 1024:
                continue
            size_stack = struct.unpack_from(">H", blob, pos + 0x1C)[0]
            size_scratch = struct.unpack_from(">H", blob, pos + 0x1E)[0]
            if size_stack > 0x2000 or size_scratch > 0x2000:
                continue
            size_io = struct.unpack_from(">I", blob, pos + 0x14)[0]
            size_out = struct.unpack_from(">I", blob, pos + 0x18)[0]
            if size_io > 0x40000 or size_out > 0x40000:
                continue
            stack = (size_stack << 4) or 8192
            scratch = size_scratch << 4
            memory = (_align1024(size_bin) + _align1024(size_io)
                      + _align1024(size_out) + _align1024(scratch + stack))
            if memory > MAX_JOB_MEMORY:
                continue

            ea_raw = struct.unpack_from(">Q", blob, pos)[0]
            ea = ea_raw & ~7
            if not ea or ea % 8:
                continue
            file_offset = _map_ea(ea, size_bin, loads)
            if file_offset is None or file_offset % 8:
                continue
            # A binary whose range contains the descriptor itself is self
            # reference noise, not a job image.
            if file_offset <= pos < file_offset + size_bin:
                continue
            binary = blob[file_offset:file_offset + size_bin]
            if not any(binary) or binary == b"\xff" * len(binary):
                continue

            sha = hashlib.sha256(binary).hexdigest()
            if sha in found:
                continue
            found[sha] = {
                "name": f"spujob_{fnv1a64(binary):016X}_{len(binary)}.bin",
                "size": len(binary),
                "sha256": sha,
                "offset": file_offset,
                "ea": f"0x{ea:08x}",
                "source": "elf",
            }
    jobs = sorted(found.values(), key=lambda item: (int(item["offset"]), str(item["name"])))
    if len(jobs) > 256:
        raise ValueError(f"implausible number of job candidates ({len(jobs)})")
    return jobs


def scan_file(path: Path) -> list[dict[str, object]]:
    return scan_jobs(path.read_bytes())
