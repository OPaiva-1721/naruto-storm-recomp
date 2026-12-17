"""Typed errors with an actionable next step.

Every failure the kit reports should tell a person what to do about it, so
the CLI prints ``error: ...`` followed by ``next:  ...``.
"""

from __future__ import annotations


class KitError(Exception):
    """Base class for every expected, user-facing failure."""

    exit_code = 1

    def __init__(self, message: str, action: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.action = action

    def render(self) -> str:
        lines = [f"error: {self.message}"]
        if self.action:
            lines.append(f"next:  {self.action}")
        return "\n".join(lines)


class ManifestError(KitError):
    """A port/backend manifest is missing, malformed or inconsistent."""


class DiscoveryError(KitError):
    """The supplied ELF cannot be inspected."""


class DumpMismatch(DiscoveryError):
    """The ELF on disk is not the one the manifest pins."""


class PlanError(KitError):
    """The stage graph declared by the backend is invalid."""


class StageError(KitError):
    """A stage could not run."""

    def __init__(self, message: str, stage: str, action: str | None = None) -> None:
        super().__init__(f"{stage}: {message}", action)
        self.stage = stage


class ContractError(StageError):
    """A stage finished but did not honour its declared outputs."""


class ContainmentError(KitError):
    """Something tried to place generated output outside the work tree."""
