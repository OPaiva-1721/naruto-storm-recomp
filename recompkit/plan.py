"""Stage graph resolution: what exists, in what order, and why it would run."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .context import Context
from .errors import PlanError
from .manifest import Backend, Stage
from .stages import cached_entry, ensure_contained, stage_inputs, stage_outputs


@dataclass(frozen=True)
class Step:
    stage: Stage
    inputs: tuple[Path, ...]
    outputs: tuple[Path, ...]
    status: str
    detail: str


def order_stages(backend: Backend) -> list[Stage]:
    """Stable topological order honouring ``needs``; declaration order breaks ties."""
    by_name = {stage.name: stage for stage in backend.stages}
    index = {stage.name: i for i, stage in enumerate(backend.stages)}
    remaining = {stage.name: set(stage.needs) for stage in backend.stages}
    ordered: list[Stage] = []
    while remaining:
        ready = sorted((name for name, deps in remaining.items() if not deps), key=index.__getitem__)
        if not ready:
            cycle = ", ".join(sorted(remaining))
            raise PlanError(f"stage dependency cycle among: {cycle}")
        name = ready[0]
        ordered.append(by_name[name])
        del remaining[name]
        for deps in remaining.values():
            deps.discard(name)
    return ordered


def _disabled(ctx: Context, stage: str) -> bool:
    override = ctx.port.overrides.get(stage, {})
    return override.get("enabled", True) is False


def _effective_stage(ctx: Context, stage: Stage) -> Stage:
    override = ctx.port.overrides.get(stage.name, {})
    if "env" not in override:
        return stage
    merged = dict(stage.env)
    merged.update(override["env"])
    return Stage(
        name=stage.name, cmd=stage.cmd, hook=stage.hook, inputs=stage.inputs,
        outputs=stage.outputs, env=merged, optional=stage.optional,
        needs=stage.needs, description=stage.description,
        harness=stage.harness, timeout=stage.timeout,
    )


def plan(ctx: Context) -> list[Step]:
    steps: list[Step] = []
    for declared in order_stages(ctx.backend):
        stage = _effective_stage(ctx, declared)
        inputs = stage_inputs(ctx, stage)
        outputs = stage_outputs(ctx, stage)
        for output in outputs:
            ensure_contained(output, ctx.work, stage.name)

        if _disabled(ctx, stage.name):
            steps.append(Step(stage, tuple(inputs), tuple(outputs), "disabled",
                              "disabled in [overrides]"))
            continue

        missing = [path for path in inputs if not path.exists()]
        if missing:
            if stage.optional:
                steps.append(Step(stage, tuple(inputs), tuple(outputs), "skipped",
                                  f"optional input absent: {missing[0].name}"))
            else:
                steps.append(Step(stage, tuple(inputs), tuple(outputs), "missing-input",
                                  f"needs {missing[0]}"))
            continue

        if cached_entry(ctx, stage, inputs) is not None:
            steps.append(Step(stage, tuple(inputs), tuple(outputs), "cached", "outputs match inputs"))
        elif any(path.exists() for path in outputs):
            steps.append(Step(stage, tuple(inputs), tuple(outputs), "stale", "inputs changed since last run"))
        else:
            steps.append(Step(stage, tuple(inputs), tuple(outputs), "pending", "will run"))
    return steps


def format_plan(ctx: Context, steps: list[Step]) -> str:
    lines = [f"port {ctx.port.name}  backend {ctx.backend.name} {ctx.backend.version}",
             f"work {ctx.work}"]
    width = max(len(step.stage.name) for step in steps)
    for step in steps:
        stage = step.stage
        label = stage.name.ljust(width)
        kind = "hook:" + (stage.hook or "") if stage.hook else "cmd"
        optional = " optional" if stage.optional else ""
        owned = " owned" if stage.harness == "owned" else ""
        lines.append(f"  {label}  {step.status:<13}  {step.detail}  [{kind}{optional}{owned}]")
        for path in step.outputs:
            lines.append(f"  {' ' * width}    -> {path}")
    return "\n".join(lines)
