"""Stage execution: one stage per call, with a declared contract and a cache.

A stage may only write inside the work tree. Its inputs must exist before it
runs and its outputs must exist afterwards; both are recorded by SHA-256 so a
later invocation can prove a stage is up to date instead of running it again.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from . import SCHEMA_VERSION, __version__
from .context import Context
from .errors import ContainmentError, ContractError, ManifestError, StageError
from .manifest import Stage
from .process import run_owned

Log = Callable[[str], None]


# ---------------------------------------------------------------------------
# Paths and contract
# ---------------------------------------------------------------------------

def stage_inputs(ctx: Context, stage: Stage) -> list[Path]:
    return [ctx.resolve(item) for item in stage.inputs]


def stage_outputs(ctx: Context, stage: Stage) -> list[Path]:
    return [ctx.resolve(item) for item in stage.outputs]


def ensure_contained(path: Path, work: Path, stage: str) -> None:
    try:
        path.resolve().relative_to(work.resolve())
    except ValueError:
        raise ContainmentError(
            f"{stage}: declared output {path} escapes the work tree {work}",
            "keep generated files under [paths].work / {work}",
        ) from None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def hash_path(path: Path) -> str:
    """Hash a file, or a directory tree (relative paths + file hashes)."""
    if not path.is_dir():
        return sha256_file(path)
    digest = hashlib.sha256()
    for child in sorted(p for p in path.rglob("*") if p.is_file()):
        relative = child.relative_to(path).as_posix()
        digest.update(relative.encode("utf-8") + b"\0" + sha256_file(child).encode("ascii") + b"\n")
    return digest.hexdigest()


def stage_env(ctx: Context, stage: Stage) -> dict[str, str]:
    env = dict(os.environ)
    for source in (ctx.port.env, stage.env):
        for key, value in source.items():
            env[key] = ctx.expand(value)
    return env


def _lock_hash(ctx: Context) -> str | None:
    if ctx.backend.lock is None:
        return None
    lock = ctx.backend_dir / ctx.backend.lock
    return sha256_file(lock) if lock.is_file() else None


def state_path(ctx: Context) -> Path:
    return ctx.work / "state.json"


def load_state(ctx: Context) -> dict[str, Any]:
    path = state_path(ctx)
    if not path.is_file():
        return {"schema": SCHEMA_VERSION, "stages": {}}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema": SCHEMA_VERSION, "stages": {}}
    if not isinstance(state, dict) or state.get("schema") != SCHEMA_VERSION:
        return {"schema": SCHEMA_VERSION, "stages": {}}
    state.setdefault("stages", {})
    return state


def save_state(ctx: Context, state: dict[str, Any]) -> None:
    ctx.work.mkdir(parents=True, exist_ok=True)
    path = state_path(ctx)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Cache key
# ---------------------------------------------------------------------------

def cache_key(ctx: Context, stage: Stage, inputs: list[Path]) -> str:
    payload = {
        "schema": SCHEMA_VERSION,
        "kit": __version__,
        "backend": ctx.backend.name,
        "backend_version": ctx.backend.version,
        "backend_lock": _lock_hash(ctx),
        "stage": stage.name,
        "hook": stage.hook,
        "cmd": list(stage.cmd) if stage.cmd else None,
        "env": {k: ctx.expand(v) for k, v in stage.env.items()},
        "port_env": {k: ctx.expand(v) for k, v in ctx.port.env.items()},
        "inputs": [[str(p), hash_path(p) if p.exists() else None] for p in inputs],
        "outputs": [str(p) for p in stage_outputs(ctx, stage)],
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def cached_entry(ctx: Context, stage: Stage, inputs: list[Path]) -> dict[str, Any] | None:
    """Return the recorded state for a stage if it is still valid."""
    if not stage.outputs:
        return None  # stages without declared outputs (run, capture) always execute
    entry = load_state(ctx).get("stages", {}).get(stage.name)
    if not entry:
        return None
    try:
        if entry.get("key") != cache_key(ctx, stage, inputs):
            return None
    except OSError:
        return None
    for raw_path, recorded in entry.get("outputs", {}).items():
        path = Path(raw_path)
        if not path.exists() or hash_path(path) != recorded:
            return None
    return entry


# ---------------------------------------------------------------------------
# Command resolution
# ---------------------------------------------------------------------------

def _load_adapter(ctx: Context) -> Any:
    adapter = ctx.backend_dir / "adapter.py"
    if not adapter.is_file():
        raise StageError(
            f"backend {ctx.backend.name!r} declares a hook but has no adapter.py",
            "<adapter>",
            f"add {adapter}",
        )
    name = f"recompkit_backend_{ctx.backend.name.replace('-', '_')}"
    spec = importlib.util.spec_from_file_location(name, adapter)
    if spec is None or spec.loader is None:
        raise StageError(f"cannot load adapter {adapter}", "<adapter>")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 - surface adapter bugs clearly
        raise StageError(f"adapter {adapter} failed to import: {exc}", "<adapter>") from None
    return module


def _normalise_commands(result: Any, stage: str) -> list[list[str]]:
    if result is None:
        return []
    if isinstance(result, str):
        result = [result]
    if not isinstance(result, (list, tuple)) or not result:
        raise StageError(f"hook returned {type(result).__name__}, expected a command or list of commands", stage)
    commands: list[list[str]] = []
    if all(isinstance(item, str) for item in result):
        commands.append([str(item) for item in result])
    else:
        for item in result:
            if not isinstance(item, (list, tuple)) or not item or not all(isinstance(x, str) for x in item):
                raise StageError("hook returned a malformed command list", stage)
            commands.append(list(item))
    return commands


def resolve_commands(ctx: Context, stage: Stage) -> list[list[str]]:
    if stage.cmd is not None:
        return [[ctx.expand(part) for part in stage.cmd]]
    module = _load_adapter(ctx)
    function = getattr(module, stage.hook or "", None)
    if not callable(function):
        raise StageError(f"adapter.py has no hook {stage.hook!r}", stage.name,
                         "define the function in backends/<name>/adapter.py")
    try:
        result = function(ctx.adapter_context())
    except ManifestError:
        raise
    except StageError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise StageError(f"hook {stage.hook} raised {type(exc).__name__}: {exc}", stage.name) from None
    return _normalise_commands(result, stage.name)


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------

def _log_tail(log_path: Path, lines: int = 3) -> str:
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    tail = [line.strip() for line in text.splitlines() if line.strip()][-lines:]
    return " | ".join(tail)


def _print_command(command: list[str], prefix: str = "  $ ") -> None:
    if os.name == "nt":
        text = subprocess.list2cmdline(command)
    else:
        text = " ".join(command)
    print(prefix + text, flush=True)


def run_stage(
    ctx: Context,
    stage: Stage,
    *,
    dry_run: bool = False,
    force: bool = False,
    timeout: float | None = None,
    no_timeout: bool = False,
    env_overrides: Mapping[str, str] | None = None,
    log: Log = print,
) -> dict[str, Any]:
    """Execute one stage. Never runs prerequisites."""
    inputs = stage_inputs(ctx, stage)
    outputs = stage_outputs(ctx, stage)
    for output in outputs:
        ensure_contained(output, ctx.work, stage.name)
    if no_timeout and timeout is not None:
        raise StageError("timeout and no_timeout are mutually exclusive", stage.name,
                         "pass one of them, not both")

    missing = [path for path in inputs if not path.exists()]
    if missing:
        if stage.optional:
            log(f"[{stage.name}] skipped: missing optional input {missing[0]}")
            return {"status": "skipped", "stage": stage.name}
        raise StageError(
            f"missing input {missing[0]}",
            stage.name,
            "run the prerequisite stage first (see `recompkit plan`)",
        )

    if not force and not dry_run:
        entry = cached_entry(ctx, stage, inputs)
        if entry is not None:
            log(f"[{stage.name}] cached (outputs unchanged)")
            return {"status": "cached", "stage": stage.name}

    commands = resolve_commands(ctx, stage)
    if not commands:
        raise StageError("resolved to no commands", stage.name)

    if dry_run:
        log(f"[{stage.name}] dry-run")
        for command in commands:
            _print_command(command)
        return {"status": "dry-run", "stage": stage.name}

    effective_timeout = None if no_timeout else (timeout if timeout is not None else stage.timeout)
    env = stage_env(ctx, stage)
    if env_overrides:
        env.update(env_overrides)
    if effective_timeout is not None:
        # Export the effective limit so wrapper stages (e.g. a capture stage
        # that must stop the game and convert frames) can reserve their own
        # cleanup time before the harness enforces it.
        env["RECOMPKIT_TIMEOUT"] = f"{effective_timeout:g}"
    else:
        env.pop("RECOMPKIT_TIMEOUT", None)
    ctx.work.mkdir(parents=True, exist_ok=True)
    log_path = ctx.work / "logs" / f"{stage.name}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    started = time.monotonic()
    for command in commands:
        _print_command(command)
        try:
            if stage.harness == "owned":
                code = run_owned(command, cwd=ctx.root, env=env, log_path=log_path,
                                 timeout=effective_timeout)
            else:
                with log_path.open("ab") as log_file:
                    log_file.write(("\n$ " + subprocess.list2cmdline(command) + "\n").encode("utf-8"))
                    log_file.flush()
                    completed = subprocess.run(
                        command,
                        cwd=str(ctx.root),
                        env=env,
                        stdout=log_file,
                        stderr=subprocess.STDOUT,
                        timeout=effective_timeout,
                    )
                code = completed.returncode
        except FileNotFoundError:
            raise StageError(
                f"command not found: {command[0]}",
                stage.name,
                "install the tool or fix the command in backend.toml",
            ) from None
        except subprocess.TimeoutExpired:
            raise StageError(
                f"timed out after {effective_timeout:g}s; see {log_path}",
                stage.name,
                "raise --timeout or inspect the log",
            ) from None
        if code != 0:
            tail = _log_tail(log_path)
            detail = f"command exited with code {code}"
            if tail:
                detail += f": {tail}"
            raise StageError(
                f"{detail} (log: {log_path})",
                stage.name,
                "inspect the log for the first real error",
            )

    absent = [path for path in outputs if not path.exists()]
    if absent:
        raise ContractError(
            f"declared output was not produced: {absent[0]}",
            stage.name,
            "fix the stage's `outputs` in backend.toml or the command that should create it",
        )

    state = load_state(ctx)
    state["stages"][stage.name] = {
        "key": cache_key(ctx, stage, inputs),
        "outputs": {str(path): hash_path(path) for path in outputs},
        "seconds": round(time.monotonic() - started, 2),
    }
    save_state(ctx, state)
    log(f"[{stage.name}] done in {state['stages'][stage.name]['seconds']:g}s")
    return {"status": "ran", "stage": stage.name, "outputs": [str(p) for p in outputs]}


def run_named(ctx: Context, backend_stage: str, **kwargs: Any) -> dict[str, Any]:
    return run_stage(ctx, ctx.backend.stage(backend_stage), **kwargs)


def remove_state(ctx: Context, stage: str | None = None) -> None:
    state = load_state(ctx)
    if stage is None:
        state["stages"] = {}
    else:
        state["stages"].pop(stage, None)
    save_state(ctx, state)
