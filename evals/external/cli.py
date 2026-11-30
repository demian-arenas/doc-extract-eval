"""CLI subcommands for ``python -m evals external fetch|screen|run|score`` (SPEC §6.7)."""

from __future__ import annotations

import argparse
import os
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal, cast, get_args

import httpx

from doc_extract_eval.extraction.render import Framing
from doc_extract_eval.llm.cassette import CassetteMissError
from doc_extract_eval.llm.client import ProviderAuthError
from evals.runner.run import DEFAULT_RUN_BUDGET_USD, LiveProvider

from .fetch import (
    FetchError,
    HashMismatchError,
    ScreenFailureError,
    fetch_external,
    screen_fetched_corpus,
)
from .runner import EXTERNAL_ARMS, ExternalArm, ExternalRunSpec, run_external
from .score import ExternalScoreError, score_external_run, smoke_score_expected
from .select import (
    DEFAULT_DATA_DIR,
    DEFAULT_MANIFEST,
    ManifestIntegrityError,
    load_manifest,
)


def _usd(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation as error:
        raise argparse.ArgumentTypeError(f"not a USD amount: {text!r}") from error
    if not value.is_finite() or value < 0:
        raise argparse.ArgumentTypeError(f"not a non-negative USD amount: {text!r}")
    return value


def add_parser(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
) -> tuple[argparse.ArgumentParser, ...]:
    """Attach ``external fetch|screen|run|score`` to ``python -m evals`` and return leaf parsers."""
    ext = commands.add_parser("external", help="opt-in ExtractBench external track (SPEC §6.7)")
    sub = ext.add_subparsers(dest="external_command", required=True)

    fetch_p = sub.add_parser(
        "fetch", help="download pinned q60_strict_clean files over HTTPS, verify SHA-256s, screen"
    )
    fetch_p.add_argument("--manifest", type=Path, help="manifest JSON path")
    fetch_p.add_argument(
        "--data-dir", type=Path, help="output dir (default data/external/extractbench)"
    )
    fetch_p.add_argument(
        "--skip-screen", action="store_true", help="skip confidentiality/PII screen after download"
    )

    screen_p = sub.add_parser(
        "screen", help="re-verify SHA-256s and run confidentiality + PII screen over fetched docs"
    )
    screen_p.add_argument("--manifest", type=Path, help="manifest JSON path")
    screen_p.add_argument("--data-dir", type=Path, help="fetched data directory")

    run_p = sub.add_parser(
        "run", help="run llm_only / llm_only_verified over fetched ExtractBench PDFs"
    )
    run_p.add_argument(
        "--arms",
        default=",".join(EXTERNAL_ARMS),
        help=f"comma-separated, from {','.join(EXTERNAL_ARMS)}",
    )
    run_p.add_argument("--provider-mode", choices=("replay", "live"), required=True)
    run_p.add_argument("--model", required=True, help="public model ID with a pricing entry")
    run_p.add_argument(
        "--max-usd", type=_usd, help="invocation spend cap; required for live, unused by replay"
    )
    run_p.add_argument("--budget-usd", type=_usd, default=DEFAULT_RUN_BUDGET_USD)
    run_p.add_argument("--framing", choices=get_args(Framing), default="delimited")
    run_p.add_argument("--repeat", type=int, default=0)
    run_p.add_argument("--limit", type=int, help="run only the first N documents (by id)")
    run_p.add_argument("--manifest", type=Path)
    run_p.add_argument("--data-dir", type=Path)
    run_p.add_argument("--pricing", type=Path)
    run_p.add_argument("--cassette", type=Path)
    run_p.add_argument("--out-dir", type=Path)
    run_p.add_argument("--skip-screen", action="store_true")
    run_p.add_argument("--workers", type=int, default=1, help="concurrent live workers (default 1)")

    score_p = sub.add_parser(
        "score", help="score predictions or run gold self-check with official llama-extract-bench"
    )
    score_p.add_argument("--run-dir", type=Path, help="directory containing predictions.json")
    score_p.add_argument(
        "--smoke",
        action="store_true",
        help="smoke-score expected_output into evals/results/scratch/ (never committed)",
    )
    score_p.add_argument("--manifest", type=Path)
    score_p.add_argument("--data-dir", type=Path)
    score_p.add_argument("--limit", type=int, help="limit documents in --smoke mode")
    score_p.add_argument("--scratch", action="store_true", help="write EvalReport to scratch/")

    return (fetch_p, screen_p, run_p, score_p)


def run(args: argparse.Namespace) -> int:
    cmd: str = args.external_command
    root: Path = args.root
    try:
        if cmd == "fetch":
            summary = fetch_external(
                root,
                manifest_path=args.manifest,
                data_dir=args.data_dir,
                run_screen=not args.skip_screen,
                progress=print,
            )
            print(
                f"external fetch: {summary.manifest_id} ({summary.n_documents} docs, "
                f"sha={summary.manifest_sha256}, downloaded={summary.downloaded_files}, "
                f"cached={summary.cached_files}, screened={summary.screened_documents})"
            )
            return 0

        if cmd == "screen":
            manifest = load_manifest(args.manifest or (root / DEFAULT_MANIFEST), verify_pinned=True)
            screen_summary = screen_fetched_corpus(
                manifest, args.data_dir or (root / DEFAULT_DATA_DIR), root=root
            )
            print(
                f"external screen: ok ({screen_summary.screened_documents} docs, "
                f"0 hits, sha={screen_summary.manifest_sha256})"
            )
            return 0

        if cmd == "run":
            arms = tuple(
                cast(ExternalArm, a.strip()) for a in str(args.arms).split(",") if a.strip()
            )
            spec = ExternalRunSpec(
                arms=arms,
                model=args.model,
                framing=args.framing,
                repeat=args.repeat,
                budget_usd=args.budget_usd,
                limit=args.limit,
            )
            live = None
            if args.provider_mode == "live":
                base_url = os.environ.get("LLM_BASE_URL")
                if not base_url:
                    raise ValueError(
                        "live external runs need LLM_BASE_URL (and LLM_API_KEY) in the environment"
                    )
                live = LiveProvider(
                    httpx.HTTPTransport(), base_url, os.environ.get("LLM_API_KEY") or None
                )
            run_summary = run_external(
                spec,
                root,
                provider_mode=cast(Literal["replay", "live"], args.provider_mode),
                manifest_path=args.manifest,
                data_dir=args.data_dir,
                pricing_path=args.pricing,
                cassette_path=args.cassette,
                out_dir=args.out_dir,
                max_usd=args.max_usd,
                live=live,
                screen_first=not args.skip_screen,
                workers=max(1, args.workers),
            )
            print(
                f"external run: {run_summary.report_id} ({run_summary.n_documents} docs, "
                f"arms={','.join(run_summary.arms)}, calls={run_summary.n_llm_calls}, "
                f"cost_usd={run_summary.total_cost_usd}, "
                f"downgraded={run_summary.downgraded_leaves}) -> {run_summary.run_dir}"
            )
            return 0

        if cmd == "score":
            if args.smoke:
                smoke = smoke_score_expected(
                    root,
                    manifest_path=args.manifest,
                    data_dir=args.data_dir,
                    limit=args.limit,
                )
                print(
                    f"external score --smoke: {smoke.manifest_id} ({smoke.n_scorable}/"
                    f"{smoke.n_documents} scorable, {smoke.scorer_package}) "
                    f"mean P={smoke.mean_precision} R={smoke.mean_recall} F1={smoke.mean_f1} "
                    f"min_F1={smoke.min_f1} -> {smoke.scratch_path}"
                )
                return 0 if smoke.min_f1 == Decimal("1.000000") else 1
            if args.run_dir is None:
                raise ValueError("external score requires --run-dir PATH or --smoke")
            report, written = score_external_run(args.run_dir, root, scratch=args.scratch)
            for arm, metrics in sorted(report.metrics.arms.items()):
                overall = metrics.f1["overall"]
                print(f"external score: {arm}: {overall}")
            print(f"external score: wrote {written}")
            return 0

        raise AssertionError(cmd)
    except (
        FetchError,
        HashMismatchError,
        ScreenFailureError,
        ManifestIntegrityError,
        ExternalScoreError,
        CassetteMissError,
        ProviderAuthError,
    ) as error:
        print(f"external {cmd}: {error}")
        return 2
