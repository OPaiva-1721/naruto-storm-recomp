"""Deterministic TOML emitter for the subset the kit generates.

Python's standard library reads TOML (``tomllib``) but cannot write it. The
discovered manifest is generated, committed and diffed by people, so its
serialisation must be stable: same input -> byte-identical output.

Supported values: str, bool, int, float, list of scalars, dict, list of dicts.
Anything else raises ``TypeError`` instead of silently emitting bad TOML.
"""

from __future__ import annotations

import math
import re
from typing import Any

_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


def _key(key: str) -> str:
    return key if _BARE_KEY.match(key) else _string(key)


def _string(value: str) -> str:
    out = ['"']
    for ch in value:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TypeError("non-finite float cannot be written to TOML")
        return repr(value)
    if isinstance(value, str):
        return _string(value)
    raise TypeError(f"unsupported TOML value: {type(value).__name__}")


def _inline(value: Any) -> str:
    if isinstance(value, list):
        if any(isinstance(item, dict) for item in value):
            raise TypeError("list of tables must be a top-level section")
        return "[" + ", ".join(_inline(item) for item in value) + "]"
    if isinstance(value, dict):
        items = ", ".join(f"{_key(k)} = {_inline(v)}" for k, v in value.items())
        return "{ " + items + " }" if items else "{}"
    return _scalar(value)


def _is_table_array(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, dict) for v in value)


def _emit_table(path: list[str], table: dict[str, Any], out: list[str], header: str | None) -> None:
    scalars = []
    children = []
    for key, value in table.items():
        if isinstance(value, dict) or _is_table_array(value):
            children.append((key, value))
        else:
            scalars.append((key, value))

    if header is not None or scalars or not children:
        if out and out[-1] != "":
            out.append("")
        if header is not None:
            out.append(header)
        for key, value in scalars:
            out.append(f"{_key(key)} = {_inline(value)}")

    for key, value in children:
        child_path = path + [key]
        dotted = ".".join(_key(part) for part in child_path)
        if isinstance(value, dict):
            _emit_table(child_path, value, out, f"[{dotted}]")
        else:
            for item in value:
                _emit_table(child_path, item, out, f"[[{dotted}]]")


def dumps(data: dict[str, Any]) -> str:
    """Serialise ``data`` as TOML, ending with a single newline."""
    if not isinstance(data, dict):
        raise TypeError("top-level TOML document must be a dict")
    out: list[str] = []
    _emit_table([], data, out, header=None)
    # Collapse accidental leading blank lines and terminate cleanly.
    while out and out[0] == "":
        out.pop(0)
    return "\n".join(out) + "\n"
