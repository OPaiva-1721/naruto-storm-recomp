"""Resolved per-invocation view of a port + backend.

Turns the portable strings in ``port.toml``/``backend.toml`` into concrete
paths and expands ``{placeholders}`` in commands and environment values.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .errors import ManifestError
from .manifest import Backend, Port

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")

#: Root of the installed kit checkout (parent of the ``recompkit`` package).
#: Backend scripts can add it to ``sys.path`` to import kit modules, whatever
#: workspace root they were invoked from.
KIT_ROOT = Path(__file__).resolve().parents[1]


def substitute(template: str, variables: dict[str, str]) -> str:
    """Replace ``{name}`` tokens for known names; reject unknown identifiers."""

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in variables:
            known = ", ".join("{" + k + "}" for k in sorted(variables))
            raise ManifestError(
                f"unknown placeholder {{{key}}} in {template!r}",
                f"known placeholders: {known}",
            )
        return variables[key]

    return _PLACEHOLDER.sub(replace, template)


@dataclass(frozen=True)
class Context:
    root: Path
    port: Port
    backend: Backend
    work: Path
    elf: Path
    source: Path | None

    @property
    def port_dir(self) -> Path:
        return self.port.dir

    @property
    def backend_dir(self) -> Path:
        return self.backend.dir

    def variables(self) -> dict[str, str]:
        values = {
            "root": self.root,
            "port": self.port_dir,
            "work": self.work,
            "backend": self.backend_dir,
            "elf": self.elf,
            "kit": KIT_ROOT,
        }
        result = {key: path.as_posix() for key, path in values.items()}
        result["stem"] = self.elf.stem
        result["game"] = self.port.name
        result["prefix"] = self.port.name.replace("-", "_")
        result["title_id"] = self.port.game.title_id
        if self.source is not None:
            result["source"] = self.source.as_posix()
        # Toolchain checkout: explicitly configured, else the conventional
        # external/ps3recomp beside the workspace root.
        sdk_raw = substitute(self.port.env.get("SDK_DIR", "external/ps3recomp"), result)
        sdk = Path(sdk_raw)
        if not sdk.is_absolute():
            sdk = self.root / sdk
        result["sdk"] = sdk.resolve().as_posix()
        binary = Path(substitute(self.port.binary, result))
        if not binary.is_absolute():
            binary = self.root / binary
        result["binary"] = binary.resolve().as_posix()
        return result

    def expand(self, template: str) -> str:
        return substitute(template, self.variables())

    def resolve(self, template: str) -> Path:
        expanded = Path(self.expand(template))
        if not expanded.is_absolute():
            expanded = self.root / expanded
        return expanded.resolve()

    def adapter_context(self) -> dict[str, object]:
        """The plain dictionary handed to backend ``adapter.py`` hooks."""
        data: dict[str, object] = {
            "root": str(self.root),
            "port": str(self.port_dir),
            "work": str(self.work),
            "backend": str(self.backend_dir),
            "elf": str(self.elf),
            "stem": self.elf.stem,
            "game": self.port.name,
            "title_id": self.port.game.title_id,
            "source": str(self.source) if self.source else None,
            "sdk": self.variables()["sdk"],
            "kit": KIT_ROOT.as_posix(),
            "env": dict(self.port.env),
        }
        return data


def make_context(root: Path, port: Port, backend: Backend) -> Context:
    root = root.resolve()
    work = Path(port.work)
    if not work.is_absolute():
        work = root / work
    work = work.resolve()
    elf = Path(port.elf)
    if not elf.is_absolute():
        elf = root / elf
    elf = elf.resolve()
    source = None
    if port.source is not None:
        source = Path(port.source)
        if not source.is_absolute():
            source = root / source
        source = source.resolve()
    return Context(root=root, port=port, backend=backend, work=work, elf=elf, source=source)
