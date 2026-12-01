"""``dee``: ingest, extract, verify, and serve from the command line (SPEC §7.2).

Configuration comes from the environment (SPEC §8); flags override the
provider mode and cassette for one invocation. Ablation knobs (``--framing``,
``--hidden-rendering``) exist here and in the evaluation runner, never in the
API. Every failure prints its stable error code on stderr and exits 2;
``dee verify`` exits 1 when any emitted claim fails verification.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final, get_args

from opentelemetry.sdk.trace import TracerProvider

from doc_extract_eval import __version__
from doc_extract_eval.api.service import (
    DEFAULT_ARM,
    ArmUnavailableError,
    ExtractionService,
    Options,
    RequestInvalidError,
)
from doc_extract_eval.api.settings import (
    ARMS,
    DEFAULT_SERVICE_MAX_CELLS,
    ConfigError,
    ProviderMode,
    Settings,
)
from doc_extract_eval.domain.models import DocumentIR, ExtractionResult, ExtractionRun
from doc_extract_eval.extraction.render import Framing, HiddenRendering
from doc_extract_eval.extraction.verify import LINE_FIELDS, VerifierInvariantError, verify
from doc_extract_eval.ingestion import IngestionError, IngestionLimits, InputFile, ingest_package
from doc_extract_eval.llm.cassette import CassetteMissError
from doc_extract_eval.llm.client import PricingRequiredError, ProviderAuthError
from doc_extract_eval.telemetry import (
    LOGGER,
    TelemetryConfigError,
    build_tracer_provider,
    configure_logging,
    error_code,
    tracer_of,
)

EXIT_FAILED_CLAIMS: Final = 1
EXIT_ERROR: Final = 2
RUNBOOK: Final = "docs/runbook.md"
EXPECTED = (
    IngestionError,
    RequestInvalidError,
    ArmUnavailableError,
    ConfigError,
    TelemetryConfigError,
    PricingRequiredError,
    CassetteMissError,
    ProviderAuthError,
)
log = logging.getLogger(f"{LOGGER}.cli")


class PackageMismatchError(ValueError):
    code: Final = "verify.package_mismatch"


def _usd(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation as error:
        raise argparse.ArgumentTypeError(f"not a USD amount: {text!r}") from error
    if not value.is_finite() or value < 0:
        raise argparse.ArgumentTypeError(f"not a non-negative USD amount: {text!r}")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dee", description="Ingest, extract, verify, and serve procurement packages."
    )
    parser.add_argument("--version", action="version", version=f"dee {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    ingest = commands.add_parser("ingest", help="ingest a package and print its IR summary")
    ingest.add_argument("files", nargs="+", type=Path, help="one .xlsx plus .txt/.md addenda")
    ingest.add_argument("--json", action="store_true", help="print the full DocumentIR as JSON")

    extract = commands.add_parser("extract", help="run one arm and print the ExtractionRun")
    extract.add_argument("files", nargs="+", type=Path, help="one .xlsx plus .txt/.md addenda")
    extract.add_argument("--arm", choices=ARMS, default=DEFAULT_ARM)
    extract.add_argument(
        "--provider-mode", choices=get_args(ProviderMode), help="default: PROVIDER_MODE"
    )
    extract.add_argument("--cassette", type=Path, help="replay cassette (default: CASSETTE_PATH)")
    extract.add_argument("--framing", choices=get_args(Framing), default="delimited")
    extract.add_argument(
        "--hidden-rendering",
        "--hidden",
        dest="hidden_rendering",
        choices=get_args(HiddenRendering),
        default="omit",
    )
    extract.add_argument("--budget-usd", type=_usd, help="default: MAX_USD_PER_RUN")
    extract.add_argument("--out", type=Path, help="write the run JSON here instead of stdout")

    check = commands.add_parser("verify", help="re-verify a run's claims against its package")
    check.add_argument("run", type=Path, help="an ExtractionRun JSON file")
    check.add_argument("files", nargs="+", type=Path, help="the package the run was made from")

    serve = commands.add_parser("serve", help="serve the HTTP API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    return parser


@contextmanager
def _open_inputs(paths: Sequence[Path]) -> Iterator[list[InputFile]]:
    """Open package paths as streams so `IngestionLimits` apply before reading bytes into RAM."""
    with ExitStack() as stack:
        yield [InputFile(path.name, stack.enter_context(path.open("rb"))) for path in paths]


def _summary(ir: DocumentIR) -> dict[str, Any]:
    """Structure and counts only; ``--json`` prints the content itself."""
    sheets = []
    if ir.workbook is not None:
        sheets = [
            {
                "name": s.name,
                "state": s.state,
                "rows": len(s.rows),
                "hidden_rows": sum(r.hidden for r in s.rows),
                "cells": sum(len(r.cells) for r in s.rows),
            }
            for s in ir.workbook.sheets
        ]
    return {
        "package_id": ir.package_id,
        "semantic_sha256": ir.semantic_sha256,
        "workbook": None if ir.workbook is None else ir.workbook.doc_id,
        "sheets": sheets,
        "texts": [
            {"doc_id": t.doc_id, "media_type": t.media_type, "sentences": len(t.sentences)}
            for t in ir.texts
        ],
        "findings": sorted({f.kind for f in ir.findings}),
    }


def _settings(args: argparse.Namespace) -> Settings:
    env = dict(os.environ)
    if getattr(args, "provider_mode", None):
        env["PROVIDER_MODE"] = args.provider_mode
    if getattr(args, "cassette", None):
        env["CASSETTE_PATH"] = str(args.cassette)
    return Settings.from_env(env)


def _provider(settings: Settings) -> TracerProvider:
    return build_tracer_provider(
        service_name=settings.otel_service_name,
        otlp_endpoint=settings.otel_exporter_otlp_endpoint,
        traces_exporter=settings.otel_traces_exporter,
    )


def _cli_limits() -> IngestionLimits:
    """Apply the DocumentIR cell cap (200k default, override via INGESTION_MAX_CELLS)."""
    raw = os.environ.get("INGESTION_MAX_CELLS", "").strip()
    if not raw:
        return IngestionLimits(max_cells=DEFAULT_SERVICE_MAX_CELLS)
    if not raw.isdigit() or int(raw) < 1:
        raise ConfigError("INGESTION_MAX_CELLS must be a positive integer")
    return IngestionLimits(max_cells=int(raw))


def _ingest(args: argparse.Namespace) -> int:
    limits = _cli_limits()
    with _open_inputs(args.files) as inputs:
        ir = ingest_package(inputs, limits)
    if args.json:
        print(ir.model_dump_json(indent=2))
    else:
        print(json.dumps(_summary(ir), indent=2))
    return 0


def _abstained(run: ExtractionRun) -> int:
    return sum(
        getattr(item, name).value is None for item in run.result.line_items for name in LINE_FIELDS
    )


def _extract(args: argparse.Namespace) -> int:
    settings = _settings(args)
    provider = _provider(settings)
    service: ExtractionService | None = None
    try:
        service = ExtractionService(settings, tracer=tracer_of(provider))
        options = Options(
            arm=args.arm,
            budget_usd=args.budget_usd,
            framing=args.framing,
            hidden_rendering=args.hidden_rendering,
        )
        with _open_inputs(args.files) as inputs:
            run, _ = service.extract(inputs, options, span_name="dee extract")
    finally:
        if service is not None:
            service.close()
        provider.shutdown()
    payload = run.model_dump_json(indent=2) + "\n"
    if args.out is None:
        sys.stdout.write(payload)
    else:
        args.out.write_text(payload, encoding="utf-8")
    print(
        f"extract: {run.run_id} arm={run.config.arm} mode={run.config.provider_mode} "
        f"status={run.status} items={len(run.result.line_items)} "
        f"abstained_fields={_abstained(run)} cost_usd={run.cost.total_usd}"
        + ("" if args.out is None else f" -> {args.out}"),
        file=sys.stderr,
    )
    return 0


def failed_claims(before: ExtractionResult, after: ExtractionResult) -> list[str]:
    """Each emitted claim the verifier rejected: removed items, downgraded fields, proposals."""
    failures = []
    kept = {item.item_id: item for item in after.line_items}
    for item in before.line_items:
        checked = kept.get(item.item_id)
        if checked is None:
            failures.append(f"{item.item_id}: item removed (anchored in hidden content)")
            continue
        for name in LINE_FIELDS:
            if getattr(item, name).value is not None and getattr(checked, name).value is None:
                failures.append(f"{item.item_id}: {name} failed citation verification")
    for proposal, checked_proposal in zip(before.amendments, after.amendments, strict=True):
        if proposal.status != "rejected" and checked_proposal.status == "rejected":
            failures.append(f"amendment {proposal.proposal_id}: {checked_proposal.reject_reason}")
    return failures


def _verify(args: argparse.Namespace) -> int:
    from pydantic import ValidationError

    try:
        run = ExtractionRun.model_validate_json(args.run.read_bytes())
    except ValidationError as error:
        first = error.errors()[0]["msg"] if error.errors() else str(error)
        raise RequestInvalidError(f"invalid run JSON in {args.run}: {first}") from None
    limits = _cli_limits()
    with _open_inputs(args.files) as inputs:
        ir = ingest_package(inputs, limits)
    if ir.semantic_sha256 != run.package.semantic_sha256:
        raise PackageMismatchError(
            f"{PackageMismatchError.code}: these files are not the package of {run.run_id}"
        )
    claims = sum(
        getattr(item, name).value is not None
        for item in run.result.line_items
        for name in LINE_FIELDS
    ) + sum(p.status != "rejected" for p in run.result.amendments)
    try:
        failures = failed_claims(run.result, verify(run.result, ir))
    except VerifierInvariantError as error:
        failures = [f"deterministic invariant: {error}"]
    for failure in failures:
        print(f"verify: FAILED {failure}")
    print(f"verify: {run.run_id}: {claims} claims checked, {len(failures)} failed")
    return EXIT_FAILED_CLAIMS if failures else 0


def _serve(args: argparse.Namespace) -> int:
    import uvicorn  # the server is only needed here

    from doc_extract_eval.api.app import create_app

    settings = Settings.from_env(os.environ)
    app = create_app(settings)
    log.info(
        "serving",
        extra={
            "event": "serve.start",
            "host": args.host,
            "port": args.port,
            "provider_mode": settings.provider_mode,
            "config": settings.summary(),
        },
    )
    uvicorn.run(app, host=args.host, port=args.port, log_config=None, access_log=False)
    return 0


COMMANDS = {"ingest": _ingest, "extract": _extract, "verify": _verify, "serve": _serve}


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    level = os.environ.get("LOG_LEVEL", "").strip().upper()
    configure_logging(level if level in logging.getLevelNamesMapping() else "INFO")
    try:
        return COMMANDS[args.command](args)
    except (*EXPECTED, PackageMismatchError) as error:
        code = error_code(error)
        message = str(error).removeprefix(f"{code}: ")
        print(f"dee {args.command}: {code}: {message}", file=sys.stderr)
        print(f"Explain: see `{code}` in {RUNBOOK} (Troubleshooting)", file=sys.stderr)
        return EXIT_ERROR
    except OSError as error:
        print(f"dee {args.command}: io.error: {error.strerror}: {error.filename}", file=sys.stderr)
        return EXIT_ERROR
