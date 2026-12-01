"""One extraction run, shared by the HTTP API and the ``dee`` CLI (SPEC §7).

`ExtractionService.extract` validates the upload set, ingests it under the
configured `IngestionLimits`, derives the content-addressed ``run_id`` of
(semantic hash, `RunConfig`), and returns the stored run when one exists.
Otherwise it runs the arm with spans around every stage and LLM call, and
stores the new run. Synchronous by design: the API calls it in a threadpool.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Final

import httpx
from opentelemetry.trace import Tracer

from doc_extract_eval.domain.canonical import canonical_sha256
from doc_extract_eval.domain.models import (
    WORKBOOK_MEDIA_TYPE,
    Arm,
    CostBlock,
    DocumentIR,
    DocumentRef,
    ExtractionRun,
    PackageRef,
    RunConfig,
    StageCost,
    run_id_for,
)
from doc_extract_eval.extraction.deterministic import rules_sha
from doc_extract_eval.extraction.gate import gate_config_sha
from doc_extract_eval.extraction.pipeline import RULE_FREE, execute_arm
from doc_extract_eval.extraction.render import Framing, HiddenRendering, prompt_sha, schema_sha
from doc_extract_eval.ingestion import InputFile, ingest_package
from doc_extract_eval.ingestion.package import TEXT_MEDIA_TYPES, doc_id_of
from doc_extract_eval.llm.cassette import Cassette, RecordingTransport, ReplayTransport
from doc_extract_eval.llm.client import ProviderCapabilities
from doc_extract_eval.llm.openai_compatible import OpenAICompatibleClient
from doc_extract_eval.store import RunStore
from doc_extract_eval.telemetry import LOGGER, RunSpans, TracedLlmClient, error_code

from .settings import ARMS, Settings

log = logging.getLogger(f"{LOGGER}.service")
DEFAULT_ARM: Final[Arm] = "llm_only_verified"


class RequestInvalidError(ValueError):
    code: Final = "request.invalid"
    http_status: Final = 400

    def __init__(self, message: str) -> None:
        super().__init__(f"{self.code}: {message}")


class RequestTimeoutError(ValueError):
    code: Final = "request.timeout"
    http_status: Final = 408

    def __init__(self, timeout_s: float) -> None:
        super().__init__(f"{self.code}: upload did not complete within {timeout_s:g}s")


class RequestTooLargeError(ValueError):
    code: Final = "request.too_large"
    http_status: Final = 413

    def __init__(self, limit: int) -> None:
        super().__init__(f"{self.code}: the request body exceeds {limit} bytes")


class ArmUnavailableError(ValueError):
    code: Final = "arm.unavailable_in_provider_mode"
    http_status: Final = 422

    def __init__(self, arm: str, settings: Settings) -> None:
        super().__init__(
            f"{self.code}: arm {arm} needs an LLM; PROVIDER_MODE={settings.provider_mode} runs "
            f"only {', '.join(settings.arms)}"
        )


def llm_request_sha(settings: Settings) -> str:
    """Hash of the wire-level LLM knobs, so changing any of them yields a new run_id."""
    return canonical_sha256(
        {
            "max_output_tokens": settings.llm_max_output_tokens,
            "provider_model": settings.llm_provider_model,
            "reasoning_effort": settings.llm_reasoning_effort,
            "reasoning_format": settings.llm_reasoning_format,
        }
    )


@dataclass(frozen=True)
class Options:
    """Per-run choices. The API sets only ``arm`` and ``budget_usd``; ablations are CLI-only."""

    arm: Arm = DEFAULT_ARM
    budget_usd: Decimal | None = None
    framing: Framing = "delimited"
    hidden_rendering: HiddenRendering = "omit"


def check_uploads(files: Sequence[InputFile]) -> None:
    """Exactly one workbook; every other file is a ``.txt`` or ``.md`` addendum."""
    workbooks = 0
    for file in files:
        if not file.name:
            raise RequestInvalidError("every uploaded file needs a file name")
        doc_id = doc_id_of(file.name)
        suffix = "." + doc_id.rpartition(".")[2].lower() if "." in doc_id else ""
        workbooks += suffix not in TEXT_MEDIA_TYPES
    if workbooks != 1:
        raise RequestInvalidError(
            f"upload exactly one .xlsx workbook plus .txt/.md addenda; got {workbooks} workbooks"
        )


def package_ref(ir: DocumentIR) -> PackageRef:
    assert ir.workbook is not None
    documents = [
        (ir.workbook.doc_id, WORKBOOK_MEDIA_TYPE, ir.workbook.byte_sha256),
        *((t.doc_id, t.media_type, t.byte_sha256) for t in ir.texts),
    ]
    refs = tuple(
        DocumentRef.model_validate({"doc_id": d, "media_type": m, "byte_sha256": b})
        for d, m, b in documents
    )
    return PackageRef(package_id=ir.package_id, documents=refs, semantic_sha256=ir.semantic_sha256)


def is_transient_partial(run: ExtractionRun) -> bool:
    """True when ``run`` is partial due to transient provider/budget failures (do not cache)."""
    return run.status == "partial" and any(
        unit.outcome in {"provider_error", "budget_exceeded"}
        for unit in run.result.escalation_units
    )


def _local_stage(stage: str, latency_ms: int) -> StageCost:
    return StageCost.model_validate(
        {
            "stage": stage,
            "latency_ms": latency_ms,
            "llm_calls": 0,
            "prompt_tokens": 0,
            "cached_prompt_tokens": 0,
            "completion_tokens": 0,
            "reasoning_tokens": 0,
            "usd": Decimal(0),
        }
    )


class _Shared(httpx.BaseTransport):
    """The live transport every run shares; closing one run's client never closes it.

    While recording, requests go one at a time, so concurrent runs never race on
    the cassette file.
    """

    def __init__(self, inner: httpx.BaseTransport, *, serialize: bool) -> None:
        self._inner = inner
        self._lock = threading.Lock() if serialize else None

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self._lock is None:
            return self._inner.handle_request(request)
        with self._lock:
            return self._inner.handle_request(request)


class ExtractionService:
    def __init__(
        self,
        settings: Settings,
        *,
        tracer: Tracer,
        store: RunStore | None = None,
        transport: httpx.BaseTransport | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """``transport`` replaces the live HTTP transport (tests inject one at this boundary)."""
        self.settings = settings
        self._tracer = tracer
        self._store = store
        self._now = now
        self._cassette = (
            Cassette.load(settings.cassette_path) if settings.cassette_path is not None else None
        )
        self._capabilities_lock = threading.Lock()
        self._cached_capabilities: ProviderCapabilities | None = None
        self._transport: httpx.BaseTransport | None = None
        self._owned_transport: httpx.BaseTransport | None = None
        if settings.provider_mode == "replay":
            assert self._cassette is not None
            self._transport = ReplayTransport(self._cassette)
        elif settings.provider_mode == "live":
            if transport is None:
                live: httpx.BaseTransport = httpx.HTTPTransport()
                self._owned_transport = live
            else:
                live = transport
            if self._cassette is not None:
                assert settings.cassette_path is not None
                assert settings.pricing is not None
                live = RecordingTransport(
                    live, self._cassette, settings.pricing, persist_to=settings.cassette_path
                )
            self._transport = _Shared(live, serialize=self._cassette is not None)

    def close(self) -> None:
        """Close the HTTP connection pool owned by this service, if any."""
        if self._owned_transport is not None:
            self._owned_transport.close()
            self._owned_transport = None

    def config(self, options: Options) -> RunConfig:
        """The run's full config; the deterministic arm needs no model, so it runs offline."""
        settings = self.settings
        if options.arm not in ARMS:
            raise RequestInvalidError(f"arm must be one of {', '.join(ARMS)}")
        if options.arm not in settings.arms:
            raise ArmUnavailableError(options.arm, settings)
        budget = settings.max_usd_per_run if options.budget_usd is None else options.budget_usd
        if not budget.is_finite() or budget < 0 or budget > settings.max_usd_per_run:
            raise RequestInvalidError(
                f"budget_usd must be between 0 and MAX_USD_PER_RUN ({settings.max_usd_per_run})"
            )
        llm = options.arm != "deterministic"
        rules = options.arm not in RULE_FREE
        pricing = settings.pricing
        return RunConfig(
            arm=options.arm,
            provider_mode=settings.provider_mode if llm else "deterministic",
            model_requested=settings.llm_model if llm else None,
            framing=options.framing,
            hidden_rendering=options.hidden_rendering,
            budget_usd=budget,
            repeat_index=0,
            limits_sha=settings.limits.limits_sha,
            rules_sha=rules_sha() if rules else None,
            gate_config_sha=gate_config_sha() if rules else None,
            prompt_sha=prompt_sha(options.arm) if llm else None,
            schema_sha=schema_sha(options.arm) if llm else None,
            pricing_sha=pricing.sha if llm and pricing is not None else None,
            llm_request_sha=llm_request_sha(settings) if llm else None,
        )

    def extract(
        self, files: Sequence[InputFile], options: Options, *, span_name: str = "dee.extraction"
    ) -> tuple[ExtractionRun, bool]:
        """The run for this upload and options, and whether this call created it."""
        config = self.config(options)
        spans = RunSpans(self._tracer, config.arm)
        with spans.span(span_name):
            try:
                with spans.span("ingest"):
                    started = time.monotonic()
                    check_uploads(files)
                    ir = ingest_package(files, self.settings.limits)
                    ingest_ms = int((time.monotonic() - started) * 1000)
                    run_id = run_id_for(ir.semantic_sha256, config)
                    spans.identify(run_id)

                def build() -> ExtractionRun:
                    return self._run(ir, config, run_id, spans, ingest_ms)

                if self._store is None:
                    run, created = build(), True
                else:
                    # Do not permanently cache runs degraded by transient provider or budget
                    # failures: retrying after provider recovery should execute cleanly.
                    run, created = self._store.get_or_create(
                        run_id, build, should_persist=lambda r: not is_transient_partial(r)
                    )
            except Exception as error:
                log.warning(
                    "extraction failed",
                    extra={
                        "event": "extraction.failed",
                        "code": error_code(error),
                        "arm": config.arm,
                        "run_id": spans.attributes.get("dee.run_id"),
                    },
                )
                raise
            log.info(
                "extraction created" if created else "extraction reused",
                extra={
                    "event": "extraction.created" if created else "extraction.reused",
                    "run_id": run.run_id,
                    "arm": config.arm,
                    "provider_mode": config.provider_mode,
                    "status": run.status,
                    "items": len(run.result.line_items),
                    "cost_usd": str(run.cost.total_usd),
                },
            )
            return run, created

    def _run(
        self,
        ir: DocumentIR,
        config: RunConfig,
        run_id: str,
        spans: RunSpans,
        ingest_ms: int,
    ) -> ExtractionRun:
        settings = self.settings
        client: TracedLlmClient | None = None
        adapter: OpenAICompatibleClient | None = None
        if config.arm != "deterministic":
            assert self._transport is not None
            assert settings.llm_model is not None
            with self._capabilities_lock:
                cached = self._cached_capabilities
            adapter = OpenAICompatibleClient(
                transport=self._transport,
                model=settings.llm_model,
                pricing=settings.pricing,
                base_url=settings.llm_base_url,
                api_key=settings.llm_api_key,
                reasoning_effort=settings.llm_reasoning_effort,
                reasoning_format=settings.llm_reasoning_format,
                provider_model=settings.llm_provider_model,
                initial_capabilities=cached,
            )
            client = TracedLlmClient(adapter, spans, settings.llm_model)
        try:
            outcome = execute_arm(
                ir,
                config,
                client,
                max_output_tokens=settings.llm_max_output_tokens,
                pricing=settings.pricing if client is not None else None,
                stage=spans.span,
            )
        finally:
            if adapter is not None:
                if adapter.capabilities is not None:
                    with self._capabilities_lock:
                        if self._cached_capabilities is None:
                            self._cached_capabilities = adapter.capabilities
                adapter.close()
        stages = (_local_stage("ingest", ingest_ms), *outcome.stages)
        return ExtractionRun(
            run_id=run_id,
            created_at=self._now(),
            package=package_ref(ir),
            config=config,
            status=outcome.status,
            result=outcome.result,
            cost=CostBlock(
                stages=stages,
                total_usd=sum((s.usd for s in stages), Decimal(0)),
                budget_usd=config.budget_usd,
                latency_source="recorded" if config.provider_mode == "replay" else "live",
            ),
            models_returned=outcome.models_returned,
        )
