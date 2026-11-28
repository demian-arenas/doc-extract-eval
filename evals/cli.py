"""``python -m evals``: the evaluation harness command line (SPEC §6.6)."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
from typing import get_args

from evals.runner import lock, report
from evals.runner.git import GitError
from evals.runner.results import verify_results
from evals.synth import cli as synth_cli

FIX_LOCK = "Fix the lock or the history it names; see docs/decisions/ADR-003."


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m evals")
    commands = parser.add_subparsers(dest="command", required=True)
    synth_cli.add_parser(commands)

    render = commands.add_parser("report", help="render README generated blocks from results")
    render.add_argument("--check", action="store_true", help="fail on drift instead of writing")
    verify = commands.add_parser("verify-results", help="reproduction gate over tracked results")
    sealer = commands.add_parser("seal", help="commit the test manifest hash to the lock, once")

    lock_parser = commands.add_parser("lock", help="pre-registration lock")
    lock_sub = lock_parser.add_subparsers(dest="lock_command", required=True)
    lock_sub.add_parser("check", help="validate the lock and the seal-before-code ordering")
    frozen = lock_sub.add_parser("freeze", help="record frozen hashes before the first sealed run")
    for name in ("rules", "gate-config", "prompt", "schema"):
        frozen.add_argument(f"--{name}-sha", required=True)
    frozen.add_argument("--n-final", type=int, required=True)
    amended = lock_sub.add_parser("amend", help="change one frozen value with a written reason")
    amended.add_argument("--field", choices=get_args(lock.FrozenField), required=True)
    amended.add_argument("--value", required=True)
    amended.add_argument("--reason", required=True)

    for leaf in (render, verify, sealer, *lock_sub.choices.values()):
        leaf.add_argument("--root", type=Path, default=Path(), help="repository root")
    return parser


def _report(args: argparse.Namespace) -> int:
    if not args.check:
        changed = report.write(args.root)
        print("report: README rendered" + ("" if changed else " (no change)"))
        return 0
    diff = report.drift(args.root)
    for line in diff:
        print(line)
    if diff:
        print("Fix: run `uv run python -m evals report` and commit README.md; never edit metrics.")
        return 1
    print("report --check: README generated blocks match evals/results")
    return 0


def _problems(name: str, problems: list[str], hint: str) -> int:
    for problem in problems:
        print(f"{name}: {problem}")
    if problems:
        print(hint)
        return 1
    print(f"{name}: passed")
    return 0


def _lock(args: argparse.Namespace) -> int:
    command: str = args.lock_command
    if command == "check":
        return _problems("lock check", lock.check(args.root), FIX_LOCK)
    current = lock.load_lock(args.root)
    if command == "freeze":
        updated = lock.freeze(
            current,
            rules_sha=args.rules_sha,
            gate_config_sha=args.gate_config_sha,
            prompt_sha=args.prompt_sha,
            schema_sha=args.schema_sha,
            n_final=args.n_final,
        )
    else:
        updated = lock.amend(current, field=args.field, value=args.value, reason=args.reason)
    lock.save_lock(args.root, updated)
    print(f"lock {command}: wrote {lock.LOCK}; commit it before any sealed evaluation")
    return 0


def run(args: argparse.Namespace) -> int:
    command: str = args.command
    if command == "synth":
        return synth_cli.run(args)
    if command == "report":
        return _report(args)
    if command == "verify-results":
        hint = "Fix: regenerate the named results from a clean tree by replay, then commit them."
        return _problems("verify-results", verify_results(args.root), hint)
    if command == "seal":
        sha = lock.seal(args.root)
        print(f"seal: sealed_test_manifest_sha {sha}; commit the lock and ADR-003 together")
        return 0
    if command == "lock":
        return _lock(args)
    raise AssertionError(command)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return run(args)
    except (ValueError, GitError) as error:
        print(f"{args.command}: {error}")
        return 2
