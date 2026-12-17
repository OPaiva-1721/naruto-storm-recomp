"""Command line interface: a thin shell over the kit modules."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import SCHEMA_VERSION, __version__
from .context import make_context
from .discover import discover, summarise
from .errors import KitError
from .evidence import format_status, record
from .manifest import load_backend, load_port
from .matrix import run_matrix
from .package import package
from .plan import format_plan, plan
from .stages import run_stage
from .verify import (audit_publication, format_findings, has_errors,
                     verify_port, verify_state)

DEFAULT_ROOT = Path(__file__).resolve().parents[1]

PORT_TEMPLATE = """# Port manifest -- the single source of truth for this game.
# Written by a person. Generated facts live in port.discovered.toml.
schema = {schema}

[game]
title_id = "{title_id}"
{extra_game}# Pin the dump after inspecting it: run `recompkit discover <game>`.
# elf_sha256 = "<sha256 of the decrypted EBOOT.elf>"

[backend]
name = "{backend}"

[paths]
elf = "{elf}"
work = "build/{name}"
{source_line}
# Uncomment when the game has known runtime variables (expanded with {{placeholders}}).
# [env]
# PS3_DEV_FLASH = "{{root}}/firmware/dev_flash"

# Scenes you intend to prove, with the last result recorded by `recompkit evidence`
# or `recompkit matrix`.
[[scenes]]
name = "boot"
expect = "unknown"
notes = "reaches the first interactive frame"

# Per-scene environment for `recompkit matrix` (attached to the [[scenes]] above;
# expanded with the usual placeholders plus {{scene}} and {{captures}}).
# [scenes.env]
# CAP_FRAMES = "1500:1:1"

# Release bundle settings for `recompkit package`:
# [package]
# include = ["controls.ini"]   # extra files/globs; the binary is always included
# exclude = ["*.pdb"]
# min_free_bytes = 12884901888
"""


def _context(args: argparse.Namespace):
    root = Path(args.root).resolve()
    port = load_port(root, args.game)
    backend = load_backend(root, port.backend_name)
    return make_context(root, port, backend)


def _cmd_new(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    if not args.game or not all(c.islower() or c.isdigit() or c in "-_" for c in args.game):
        raise KitError(f"invalid port name {args.game!r}", "use lowercase letters, digits, '-' or '_'")
    target_dir = root / "ports" / args.game
    target = target_dir / "port.toml"
    if target.exists() and not args.force:
        raise KitError(f"{target} already exists", "pass --force to overwrite or pick another name")
    extra = ""
    if args.title:
        extra += f'title = "{args.title}"\n'
    if args.version:
        extra += f'version = "{args.version}"\n'
    source_line = f'source = "{args.source}"\n' if args.source else ""
    target_dir.mkdir(parents=True, exist_ok=True)
    target.write_text(PORT_TEMPLATE.format(
        schema=SCHEMA_VERSION,
        title_id=args.title_id,
        extra_game=extra,
        backend=args.backend,
        elf=args.elf or f"game/{args.title_id}/EBOOT.elf",
        name=args.game,
        source_line=source_line,
    ), encoding="utf-8")
    print(f"created {target}")
    print("next: put your decrypted EBOOT.elf at [paths].elf, then run `recompkit discover {}`".format(args.game))
    return 0


def _cmd_discover(args: argparse.Namespace) -> int:
    ctx = _context(args)
    doc = discover(ctx, allow_mismatch=args.allow_mismatch, timeout=args.timeout)
    print(summarise(doc))
    return 0


def _cmd_plan(args: argparse.Namespace) -> int:
    ctx = _context(args)
    print(format_plan(ctx, plan(ctx)))
    return 0


def _cmd_stage(args: argparse.Namespace) -> int:
    ctx = _context(args)
    stage = ctx.backend.stage(args.stage)
    result = run_stage(ctx, stage, dry_run=args.dry_run, force=args.force,
                       timeout=args.timeout, no_timeout=args.no_timeout)
    if result["status"] == "skipped":
        return 0
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    ctx = _context(args)
    findings = verify_port(ctx) + verify_state(ctx)
    if args.publication:
        findings += audit_publication(ctx.root)
    print(format_findings(f"verify {ctx.port.name}", findings))
    return 1 if has_errors(findings) else 0


def _cmd_package(args: argparse.Namespace) -> int:
    ctx = _context(args)
    package(ctx)
    return 0


def _cmd_matrix(args: argparse.Namespace) -> int:
    ctx = _context(args)
    result = run_matrix(ctx, stage=args.stage, scenes=args.scene,
                        no_record=args.no_record, run_id=args.run_id)
    return 1 if result["failed"] else 0


def _cmd_evidence(args: argparse.Namespace) -> int:
    ctx = _context(args)
    target = record(ctx, args.scene, args.result, artifacts=args.artifact or (), note=args.note)
    print(f"recorded {args.scene}={args.result} -> {target}")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    port = load_port(root, args.game)
    print(format_status(root, port))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="recompkit",
        description="Toolchain-agnostic pipeline for recompilation ports.",
    )
    parser.add_argument("--root", default=str(DEFAULT_ROOT),
                        help="workspace root holding ports/ and backends/ (default: this checkout)")
    parser.add_argument("--version", action="version", version=f"recompkit {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, help_text: str, handler):
        command = sub.add_parser(name, help=help_text)
        command.set_defaults(handler=handler)
        return command

    p = add("new", "scaffold a new port manifest", _cmd_new)
    p.add_argument("game")
    p.add_argument("--title-id", required=True)
    p.add_argument("--title")
    p.add_argument("--version")
    p.add_argument("--elf")
    p.add_argument("--backend", default="ps3recomp")
    p.add_argument("--source")
    p.add_argument("--force", action="store_true")

    p = add("discover", "inspect the dump and write port.discovered.toml", _cmd_discover)
    p.add_argument("game")
    p.add_argument("--allow-mismatch", action="store_true",
                   help="inspect a dump whose sha256 differs from the pinned one")
    p.add_argument("--timeout", type=float)

    p = add("plan", "show the stage graph and why each stage would run", _cmd_plan)
    p.add_argument("game")

    p = add("stage", "run exactly one stage", _cmd_stage)
    p.add_argument("game")
    p.add_argument("stage")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true", help="ignore the cache and run again")
    limit = p.add_mutually_exclusive_group()
    limit.add_argument("--timeout", type=float)
    limit.add_argument("--no-timeout", action="store_true",
                       help="run without a time limit (interactive run; Ctrl+C stops an owned tree)")

    p = add("verify", "check manifest, cache and publication hygiene", _cmd_verify)
    p.add_argument("game")
    p.add_argument("--publication", action="store_true", help="also scan the tree for game artifacts")

    p = add("package", "build the reproducible release bundle from manifest and build", _cmd_package)
    p.add_argument("game")

    p = add("matrix", "run declared scenes and record their evidence", _cmd_matrix)
    p.add_argument("game")
    p.add_argument("--scene", action="append", help="run only this scene (repeatable)")
    p.add_argument("--stage", help="backend stage to run per scene (default: cap if present, else run)")
    p.add_argument("--no-record", action="store_true",
                   help="do not write evidence/<game>/<scene>.json")
    p.add_argument("--run-id", help="stable id for the matrix run directory")

    p = add("evidence", "record a scene result as evidence", _cmd_evidence)
    p.add_argument("game")
    p.add_argument("scene")
    p.add_argument("--result", required=True, choices=("pass", "fail", "blocked"))
    p.add_argument("--artifact", action="append", help="file that backs the claim (repeatable)")
    p.add_argument("--note")

    p = add("status", "show declared scenes and their last recorded result", _cmd_status)
    p.add_argument("game")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args) or 0)
    except KitError as exc:
        print(exc.render(), file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
