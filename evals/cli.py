"""``python -m evals``: the evaluation harness command line (SPEC §6.6)."""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import get_args

import httpx

from doc_extract_eval.extraction.render import Framing, HiddenRendering
from doc_extract_eval.llm.cassette import CassetteMissError
from doc_extract_eval.llm.client import ProviderAuthError
from evals.bench.ingest import BenchmarkError, run_benchmark
from evals.demo import run_demo
from evals.external import cli as external_cli
from evals.runner import lock, report
from evals.runner.git import GitError
from evals.runner.pilot import log_pilot, pilot_summary
from evals.runner.results import (
    DirtyTreeError,
    NotReproducibleError,
    ResultWriter,
    verify_results,
)
from evals.runner.run import (
    ARMS,
    DEFAULT_RUN_BUDGET_USD,
    LiveProvider,
    RunSpec,
    RunSplit,
    reproduce,
    run_eval,
)
from evals.schemas import EvalReport
from evals.synth import cli as synth_cli

FIX_LOCK = "Fix the lock or the history it names; see docs/decisions/ADR-003."


def _usd(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation as error:
        raise argparse.ArgumentTypeError(f"not a USD amount: {text!r}") from error
    if not value.is_finite() or value < 0:
        raise argparse.ArgumentTypeError(f"not a non-negative USD amount: {text!r}")
    return value


def _add_run(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
) -> argparse.ArgumentParser:
    runner = commands.add_parser("run", help="run arms on a synthetic split, write an EvalReport")
    runner.add_argument("--split", choices=get_args(RunSplit), required=True)
    runner.add_argument("--arms", required=True, help=f"comma-separated, from {','.join(ARMS)}")
    runner.add_argument("--provider-mode", choices=("replay", "live"), required=True)
    runner.add_argument("--model", required=True, help="public model ID with a pricing entry")
    runner.add_argument(
        "--max-usd", type=_usd, help="invocation spend cap; required for live, unused by replay"
    )
    runner.add_argument("--repeat", type=int, default=0, help="repeat index (0 = confirmatory)")
    runner.add_argument(
        "--budget-usd", type=_usd, default=DEFAULT_RUN_BUDGET_USD, help="per-run budget"
    )
    runner.add_argument("--limit", type=int, help="run only the first N packages (by id)")
    runner.add_argument("--framing", choices=get_args(Framing), default="delimited")
    runner.add_argument("--hidden", choices=get_args(HiddenRendering), default="omit")
    runner.add_argument("--pricing", type=Path, help="pricing file (default evals/pricing.toml)")
    runner.add_argument("--cassette", type=Path, help="cassette path (default per split, model)")
    runner.add_argument("--scratch", action="store_true", help="write to evals/results/scratch/")
    return runner


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m evals")
    commands = parser.add_subparsers(dest="command", required=True)
    synth_cli.add_parser(commands)

    render = commands.add_parser("report", help="render README generated blocks from results")
    render.add_argument("--check", action="store_true", help="fail on drift instead of writing")
    verify = commands.add_parser("verify-results", help="reproduction gate over tracked results")
    sealer = commands.add_parser("seal", help="commit the test manifest hash to the lock, once")
    demo = commands.add_parser("demo", help="offline end-to-end demo (make demo)")
    runner = _add_run(commands)
    piloting = commands.add_parser("pilot", help="pilot acceptance and power (ADR-003)")
    piloting.add_argument("--report", type=Path, required=True, help="a pilot EvalReport JSON")
    piloting.add_argument(
        "--log",
        action="store_true",
        help="append this evaluation to the pilot log, accepted or not",
    )

    bench = commands.add_parser("bench", help="ingestion benchmark (SPEC §6.8)")
    bench_sub = bench.add_subparsers(dest="bench_command", required=True)
    ingest = bench_sub.add_parser(
        "ingest", help="scanner vs python-calamine and openpyxl; writes a BenchmarkReport"
    )
    ingest.add_argument("--dense", action="store_true", help="add the 10M-cell dense case")
    ingest.add_argument("--scratch", action="store_true", help="write to evals/results/scratch/")
    ingest.add_argument("--perf-dir", type=Path, help="perf split directory (default generated)")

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

    external_leaves = external_cli.add_parser(commands)

    leaves = (
        render,
        verify,
        sealer,
        demo,
        runner,
        piloting,
        ingest,
        *lock_sub.choices.values(),
        *external_leaves,
    )
    for leaf in leaves:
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


def _run(args: argparse.Namespace) -> int:
    spec = RunSpec(
        split=args.split,
        arms=tuple(a.strip() for a in args.arms.split(",") if a.strip()),
        model=args.model,
        framing=args.framing,
        hidden=args.hidden,
        repeat=args.repeat,
        budget_usd=args.budget_usd,
        limit=args.limit,
    )
    live = None
    scratch: bool = args.scratch
    if args.provider_mode == "live":
        base_url = os.environ.get("LLM_BASE_URL")
        if not base_url:
            raise ValueError("live needs LLM_BASE_URL (and LLM_API_KEY) in the environment")
        live = LiveProvider(httpx.HTTPTransport(), base_url, os.environ.get("LLM_API_KEY") or None)
        if not scratch:
            print("run: live recording changes evals/cassettes/, so this report goes to scratch")
            scratch = True
    writer = ResultWriter(args.root, scratch=scratch)  # a tracked write refuses a dirty tree now
    try:
        result = run_eval(
            spec,
            args.root,
            provider_mode=args.provider_mode,
            pricing_path=args.pricing,
            cassette_path=args.cassette,
            max_usd=args.max_usd,
            live=live,
            own_writes=writer.written,
        )
    except CassetteMissError as error:
        print(f"run: {error}")
        print(
            "Fix: record it with --provider-mode live under an approved cap, or match the "
            "recording's --model, --repeat, --framing, and --hidden."
        )
        return 2
    except ProviderAuthError as error:
        print(f"run: {error}")
        print("Fix: check LLM_API_KEY for the configured LLM_BASE_URL; nothing was scored.")
        return 2
    except NotReproducibleError as error:
        print(f"run: {error}")
        print("Explain: the cassette was saved; compare its records with the replayed runs.")
        return 2
    path = writer.write(result)
    for arm, metrics in sorted(result.metrics.arms.items()):
        f1 = metrics.f1["overall"]
        units = metrics.escalation["units_by_outcome"]
        shown = f1["f1"] if isinstance(f1, dict) else f1
        print(f"run: {arm}: F1 {shown}, units {json.dumps(units, sort_keys=True)}")
    print(f"run: wrote {path} (cost_usd {result.stamp.cost_usd})")
    if args.provider_mode == "live":
        print(f"run: record→replay reproduced all {result.stamp.n_packages} recorded runs")
        print("Next: commit the cassette, then rerun with --provider-mode replay to track it.")
    return 0


def _pilot(args: argparse.Namespace) -> int:
    data = json.loads((args.root / args.report).read_bytes())
    evaluated = EvalReport.model_validate(data)
    summary = pilot_summary(evaluated)
    print(json.dumps(summary.as_json(), indent=2, sort_keys=True))
    if args.log:
        print(f"pilot: logged to {log_pilot(args.root, evaluated, summary).relative_to(args.root)}")
    if summary.accepted:
        print("pilot: accepted")
        return 0
    print(
        "pilot: not accepted; recalibrate generator hardness on dev and re-run the full pilot "
        "(ADR-003), logging every pilot"
    )
    return 1


def _bench(args: argparse.Namespace) -> int:
    report, path = run_benchmark(
        args.root, dense=args.dense, scratch=args.scratch, perf_dir=args.perf_dir
    )
    for scale, order in report.speed_ranking.items():
        print(f"bench: {scale}: fastest first: {', '.join(order)}")
    print(f"bench: wrote {path}")
    return 0


def run(args: argparse.Namespace) -> int:
    command: str = args.command
    if command == "synth":
        return synth_cli.run(args)
    if command == "report":
        return _report(args)
    if command == "verify-results":
        hint = "Fix: regenerate the named results from a clean tree by replay, then commit them."
        return _problems("verify-results", verify_results(args.root, reproduce), hint)
    if command == "seal":
        sha = lock.seal(args.root)
        print(f"seal: sealed_test_manifest_sha {sha}; commit the lock and ADR-003 together")
        return 0
    if command == "lock":
        return _lock(args)
    if command == "run":
        return _run(args)
    if command == "pilot":
        return _pilot(args)
    if command == "bench":
        return _bench(args)
    if command == "external":
        return external_cli.run(args)
    if command == "demo":
        return run_demo(args.root)
    raise AssertionError(command)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return run(args)
    except (ValueError, GitError, DirtyTreeError, BenchmarkError) as error:
        print(f"{args.command}: {error}")
        return 2
