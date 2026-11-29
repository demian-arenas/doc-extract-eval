"""Manual OpenTelemetry spans for one extraction run (SPEC §7.4).

A run has one root span, one child span per local stage (``ingest``,
``extract.deterministic``, ``gate``, ``amendments.apply``, ``verify``,
``reconcile``), and one ``chat {model}`` span per LLM call with the GenAI
semantic-convention attributes pinned to `SEMCONV_SCHEMA_URL`. Every span
carries ``dee.run_id`` and ``dee.arm``.

Attributes are built only from run metadata: IDs, the arm, token counts,
costs, attempts, status codes, and error codes. Prompt and completion text,
cell values, addendum text, and credentials never reach a span, and exceptions
are never recorded as span events, because their messages are not vetted.

Spans are exported only when configured: OTLP/HTTP when an endpoint is set
(the ``otlp`` extra), or the console exporter on stderr.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Final

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
)
from opentelemetry.trace import Span, Status, StatusCode, Tracer
from opentelemetry.util.types import AttributeValue

from doc_extract_eval import __version__
from doc_extract_eval.llm.client import CallRecord, LlmClient, LlmRequest, LlmResponse
from doc_extract_eval.llm.client import ProviderCapabilities as Capabilities

TRACER_NAME: Final = "doc_extract_eval"
# The GenAI attribute names below follow this semantic-convention version.
SEMCONV_SCHEMA_URL: Final = "https://opentelemetry.io/schemas/1.44.0"
TRACES_EXPORTERS: Final = ("", "none", "console", "otlp")
OTLP_FIX: Final = "install the exporter with `uv sync --extra otlp`"


class TelemetryConfigError(ValueError):
    code: Final = "config.invalid"


def build_tracer_provider(
    *,
    service_name: str,
    otlp_endpoint: str | None,
    traces_exporter: str | None,
    exporter: SpanExporter | None = None,
) -> TracerProvider:
    """A provider that exports only when configured; ``exporter`` is for tests."""
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    if exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        return provider
    chosen = (traces_exporter or "").strip().lower()
    if chosen not in TRACES_EXPORTERS:
        raise TelemetryConfigError(
            f"{TelemetryConfigError.code}: OTEL_TRACES_EXPORTER must be one of "
            f"{', '.join(repr(e) for e in TRACES_EXPORTERS)}"
        )
    if chosen == "none":
        return provider
    if chosen == "console":
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter(out=sys.stderr)))
        return provider
    if not otlp_endpoint:
        if chosen == "otlp":
            raise TelemetryConfigError(
                f"{TelemetryConfigError.code}: OTEL_TRACES_EXPORTER=otlp needs "
                "OTEL_EXPORTER_OTLP_ENDPOINT"
            )
        return provider
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    except ImportError:
        raise TelemetryConfigError(
            f"{TelemetryConfigError.code}: OTEL_EXPORTER_OTLP_ENDPOINT is set; {OTLP_FIX}"
        ) from None
    endpoint = otlp_endpoint.rstrip("/") + "/v1/traces"
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    return provider


def tracer_of(provider: TracerProvider) -> Tracer:
    return provider.get_tracer(TRACER_NAME, __version__, schema_url=SEMCONV_SCHEMA_URL)


def error_code(error: BaseException) -> str:
    """A stable code for a failure: the error's ``code``, else its class name."""
    code = getattr(error, "code", None)
    return code if isinstance(code, str) else type(error).__name__


def _fail(span: Span, error: BaseException) -> None:
    span.set_status(Status(StatusCode.ERROR))
    span.set_attribute("error.type", error_code(error))


class RunSpans:
    """The spans of one run. ``identify`` backfills ``dee.run_id`` once it is known."""

    def __init__(self, tracer: Tracer, arm: str) -> None:
        self._tracer = tracer
        self.attributes: dict[str, AttributeValue] = {"dee.arm": arm}
        self._open: list[Span] = []

    @contextmanager
    def span(self, name: str) -> Iterator[Span]:
        """A child of the current span (the root when none is open); the pipeline's stage hook."""
        with self._tracer.start_as_current_span(
            name,
            attributes=self.attributes,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            self._open.append(span)
            try:
                yield span
            except BaseException as error:
                _fail(span, error)
                raise
            finally:
                self._open.remove(span)

    def identify(self, run_id: str) -> None:
        self.attributes["dee.run_id"] = run_id
        for span in self._open:
            span.set_attribute("dee.run_id", run_id)

    def llm_calls(self, model: str, records: Sequence[CallRecord], ended_ns: int) -> None:
        """One ``chat {model}`` span per HTTP exchange, laid end to end before ``ended_ns``."""
        end = ended_ns
        windows = []
        for record in reversed(records):
            start = end - record.local_latency_ms * 1_000_000
            windows.append((start, end))
            end = start
        for record, (start, end) in zip(records, reversed(windows), strict=True):
            attributes: dict[str, AttributeValue] = {
                **self.attributes,
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": model,
                "gen_ai.usage.input_tokens": record.usage.prompt_tokens,
                "gen_ai.usage.output_tokens": record.usage.completion_tokens,
                "gen_ai.response.finish_reasons": (
                    () if record.finish_reason is None else (record.finish_reason,)
                ),
                "dee.llm.cached_input_tokens": record.usage.cached_prompt_tokens,
                "dee.llm.reasoning_tokens": record.usage.reasoning_tokens,
                "dee.llm.cost_usd": float(record.cost_usd),
                "dee.llm.attempt": record.attempts,
                "dee.llm.call_kind": record.kind,
            }
            if record.model_returned is not None:
                attributes["gen_ai.response.model"] = record.model_returned
            if record.status_code is not None:
                attributes["http.response.status_code"] = record.status_code
            span = self._tracer.start_span(f"chat {model}", attributes=attributes, start_time=start)
            if record.status_code is None or record.status_code >= 400:
                span.set_status(Status(StatusCode.ERROR))
                span.set_attribute(
                    "error.type",
                    "transport_error" if record.status_code is None else str(record.status_code),
                )
            span.end(end_time=end)

    def failed_call(self, model: str, error: BaseException) -> None:
        """A ``chat {model}`` span for a call that aborted the run (auth, cassette miss)."""
        span = self._tracer.start_span(
            f"chat {model}",
            attributes={
                **self.attributes,
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": model,
            },
        )
        _fail(span, error)
        span.end()


class TracedLlmClient:
    """An `LlmClient` that emits one ``chat {model}`` span per HTTP exchange of each call."""

    def __init__(self, inner: LlmClient, spans: RunSpans, model: str) -> None:
        self._inner = inner
        self._spans = spans
        self._model = model

    @property
    def capabilities(self) -> Capabilities | None:
        return self._inner.capabilities

    def complete(self, request: LlmRequest) -> LlmResponse:
        try:
            response = self._inner.complete(request)
        except Exception as error:
            self._spans.failed_call(self._model, error)
            raise
        self._spans.llm_calls(self._model, response.calls, time.time_ns())
        return response
