"""Synthetic fixtures: a valid-enough PS3 ELF64 built in memory from nothing.

No game data is ever needed to test the kit.
"""

from __future__ import annotations

import shutil
import struct
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKENDS_SRC = REPO_ROOT / "backends"

DEFAULT_NIDS = (0x11111111, 0x22222222, 0x11111111, 0x33333333)


def build_elf(
    path: Path,
    *,
    nids: tuple[int, ...] = DEFAULT_NIDS,
    entry: int = 0x00100000,
    machine: int = 21,
    elf_class: int = 2,
    elf_data: int = 2,
    etype: int = 2,
) -> Path:
    names = b"\x00.text\x00.rodata.sceNid\x00.shstrtab\x00"
    off_text = names.index(b".text")
    off_nid = names.index(b".rodata.sceNid")
    off_str = names.index(b".shstrtab")

    data_off = 256
    text_off = data_off
    text_size = 64
    nid_off = text_off + text_size
    nid_bytes = b"".join(struct.pack(">I", word) for word in nids)
    str_off = nid_off + len(nid_bytes)
    shoff = (str_off + len(names) + 7) & ~7
    shnum = 4

    total = shoff + shnum * 64
    blob = bytearray(total)

    ident = b"\x7fELF" + bytes([elf_class, elf_data, 1, 0]) + b"\x00" * 8
    header = struct.pack(
        ">HHIQQQIHHHHHH",
        etype, machine, 1, entry, 64, shoff, 0, 64, 56, 2, 64, shnum, 3,
    )
    blob[0:64] = ident + header

    ph1 = struct.pack(">IIQQQQQQ", 1, 5, text_off, 0x10000, 0x10000,
                      text_size + len(nid_bytes), 0x1000, 0x100)
    ph2 = struct.pack(">IIQQQQQQ", 1, 6, text_off, 0x20000, 0x20000, text_size, 0x2000, 0x100)
    blob[64:120] = ph1
    blob[120:176] = ph2

    blob[text_off:text_off + text_size] = b"\x60\x00\x00\x00" * 16  # nop-ish
    blob[nid_off:nid_off + len(nid_bytes)] = nid_bytes
    blob[str_off:str_off + len(names)] = names

    def section(name_off: int, kind: int, flags: int, addr: int, offset: int,
                size: int, align: int, entsize: int) -> bytes:
        return struct.pack(">IIQQQQIIQQ", name_off, kind, flags, addr, offset,
                           size, 0, 0, align, entsize)

    sections = [
        bytes(64),
        section(off_text, 1, 6, 0x10000, text_off, text_size, 16, 0),
        section(off_nid, 1, 2, 0x10000 + text_size, nid_off, len(nid_bytes), 4, 4),
        section(off_str, 3, 0, 0, str_off, len(names), 1, 0),
    ]
    for index, raw in enumerate(sections):
        blob[shoff + index * 64:shoff + (index + 1) * 64] = raw

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(blob))
    return path


def make_workspace(root: Path, *, game: str = "demo", elf_name: str = "EBOOT.elf",
                   backend: str = "fake", pin_sha: bool = True,
                   paths_extra: str = "") -> dict[str, Path]:
    """Create a self-contained workspace with a backend copy and one port."""
    shutil.copytree(BACKENDS_SRC / "fake", root / "backends" / "fake",
                    ignore=shutil.ignore_patterns("__pycache__"))
    if backend in ("ps3recomp", "cmake"):
        shutil.copytree(BACKENDS_SRC / backend, root / "backends" / backend,
                        ignore=shutil.ignore_patterns("__pycache__"))
    elf = root / "game" / "BLES12345" / elf_name
    build_elf(elf)
    import hashlib

    digest = hashlib.sha256(elf.read_bytes()).hexdigest()
    pinned = f'elf_sha256 = "{digest}"' if pin_sha else ""
    port_dir = root / "ports" / game
    port_dir.mkdir(parents=True, exist_ok=True)
    (port_dir / "port.toml").write_text(f"""schema = 1

[game]
title_id = "BLES12345"
title = "Synthetic Demo"
version = "01.00"
{pinned}

[backend]
name = "{backend}"

[paths]
elf = "game/BLES12345/{elf_name}"
work = "build/{game}"
{paths_extra}

[[scenes]]
name = "boot"
expect = "unknown"

[[scenes]]
name = "battle"
expect = "unknown"
""", encoding="utf-8")
    return {"root": root, "elf": elf, "port": port_dir / "port.toml"}
