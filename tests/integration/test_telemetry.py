"""Spans and JSON logs of a run, through the API (SPEC §7.4; AC #16).

An `InMemorySpanExporter` captures one replayed `hybrid_verified` run and one
deterministic run. The tests check the exact span tree, the GenAI attributes on
every ``chat {model}`` span, ``dee.run_id`` and ``dee.arm`` on every span, and
that no attribute carries document content, prompt text, or a credential.
"""

from __future__ import annotations

import io
import json
import logging
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from doc_extract_eval.api.app import create_app
from doc_extract_eval.api.settings import Settings
from doc_extract_eval.domain.models import ExtractionRun
from doc_extract_eval.ingestion import IngestionLimits, InputFile, ingest_package
from doc_extract_eval.telemetry import LOGGER, build_tracer_provider, configure_logging
from tests.service_support import (
    API_KEY,
    MODEL,
    call,
    deterministic_settings,
    dev_package,
    replay_settings,
    uploads,
)

pytestmark = pytest.mark.usefixtures("no_network")
PACKAGE = dev_package()
ROOT_NAME = "POST /v1/extractions"
GENAI = (
    "gen_ai.operation.name",
    "gen_ai.request.model",
    "gen_ai.response.model",
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
    "gen_ai.response.finish_reasons",
    "dee.llm.cached_input_tokens",
    "dee.llm.cost_usd",
    "dee.llm.attempt",
)


@pytest.fixture
def logs() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    configure_logging("INFO", stream)
    yield stream
    logging.getLogger(LOGGER).handlers.clear()


def traced_run(settings: Settings, **data: str) -> tuple[ExtractionRun, list[ReadableSpan]]:
    exporter = InMemorySpanExporter()
    provider = build_tracer_provider(
        service_name="test", otlp_endpoint=None, traces_exporter=None, exporter=exporter
    )
    app = create_app(settings, tracer_provider=provider)
    response = call(app, "POST", "/v1/extractions", files=uploads(PACKAGE), data=data)
    assert response.status_code == 201, response.text
    return ExtractionRun.model_validate_json(response.content), list(exporter.get_finished_spans())


def document_strings() -> set[str]:
    """Every cell value, comment, and addendum sentence of the uploaded package."""
    ir = ingest_package([InputFile(n, d) for n, d in PACKAGE.items()], IngestionLimits())
    assert ir.workbook is not None
    strings: set[str] = set()
    for sheet in ir.workbook.sheets:
        for row in sheet.rows:
            for cell in row.cells:
                strings.update(v for v in (cell.lexical, cell.comment, cell.formula) if v)
    for text in ir.texts:
        strings.update(text.text[s.start : s.end] for s in text.sentences)
    return strings


def string_values(spans: list[ReadableSpan]) -> list[str]:
    values: list[str] = []
    for span in spans:
        for value in (span.attributes or {}).values():
            items = value if isinstance(value, tuple) else (value,)
            values.extend(item for item in items if isinstance(item, str))
    return values


def children(spans: list[ReadableSpan], root: ReadableSpan) -> list[ReadableSpan]:
    return [s for s in spans if s.parent is not None and s.parent.span_id == root.context.span_id]


def test_a_replayed_hybrid_run_emits_the_exact_span_tree(tmp_path: Path, logs: io.StringIO) -> None:
    settings = replay_settings(tmp_path / "runs", llm_api_key=API_KEY)
    run, spans = traced_run(settings, arm="hybrid_verified")
    roots = [s for s in spans if s.parent is None]
    assert [s.name for s in roots] == [ROOT_NAME]
    root = roots[0]
    names = Counter(s.name for s in children(spans, root))
    llm_calls = sum(s.llm_calls for s in run.cost.stages)
    assert llm_calls > 0
    assert names == Counter(
        {
            "ingest": 1,
            "extract.deterministic": 1,
            "gate": 1,
            "amendments.apply": 1,
            "verify": 1,
            "reconcile": 1,
            f"chat {MODEL}": llm_calls,
        }
    )
    assert len(spans) == 1 + sum(names.values())  # nothing nests below the stages
    for span in spans:
        assert span.attributes is not None
        assert span.attributes["dee.run_id"] == run.run_id
        assert span.attributes["dee.arm"] == "hybrid_verified"
        assert span.context.trace_id == root.context.trace_id

    chats = [s for s in spans if s.name == f"chat {MODEL}"]
    for span in chats:
        attributes = span.attributes or {}
        assert set(GENAI) <= set(attributes)
        assert attributes["gen_ai.operation.name"] == "chat"
        assert attributes["gen_ai.request.model"] == MODEL
        assert attributes["gen_ai.response.model"] in run.models_returned
        assert attributes["gen_ai.response.finish_reasons"] == ("stop",)
        assert isinstance(attributes["dee.llm.attempt"], int)
        assert attributes["dee.llm.attempt"] >= 1
    total_input = sum(s.prompt_tokens for s in run.cost.stages)
    assert sum(s.attributes["gen_ai.usage.input_tokens"] for s in chats) == total_input  # type: ignore[index,misc]
    cost = sum(s.attributes["dee.llm.cost_usd"] for s in chats)  # type: ignore[index,misc]
    assert cost == pytest.approx(float(run.cost.total_usd))

    lines = [json.loads(line) for line in logs.getvalue().splitlines()]
    created = [line for line in lines if line.get("event") == "extraction.created"]
    assert len(created) == 1
    assert created[0]["run_id"] == run.run_id
    assert created[0]["trace_id"] == format(root.context.trace_id, "032x")
    assert all("created" not in line for line in lines)  # `LogRecord.created` is not a field


def test_no_span_or_log_carries_document_content_or_secrets(
    tmp_path: Path, logs: io.StringIO
) -> None:
    settings = replay_settings(tmp_path / "runs", llm_api_key=API_KEY)
    run, spans = traced_run(settings)
    content = {s for s in document_strings() if len(s) >= 4}
    assert content  # the package has cells and sentences to leak
    values = string_values(spans)
    for value in values:
        assert value not in content
        assert not any(piece in value for piece in content if len(piece) >= 8), value
    allowed = {
        run.run_id,
        run.config.arm,
        "chat",
        MODEL,
        *run.models_returned,
        "stop",
        "call",
        "probe",
        "repair",
    }
    assert set(values) <= allowed
    assert all(
        not any(piece in line for piece in content if len(piece) >= 8)
        for line in logs.getvalue().splitlines()
    )
    assert API_KEY not in logs.getvalue()
    assert all(API_KEY not in value for value in values)


def test_a_deterministic_run_has_only_the_stages_it_runs(tmp_path: Path) -> None:
    run, spans = traced_run(deterministic_settings(tmp_path / "runs"), arm="deterministic")
    root = next(s for s in spans if s.parent is None)
    assert sorted(s.name for s in children(spans, root)) == [
        "amendments.apply",
        "extract.deterministic",
        "ingest",
        "reconcile",
        "verify",
    ]
    assert {s.attributes["dee.run_id"] for s in spans} == {run.run_id}  # type: ignore[index]
    assert {s.attributes["dee.arm"] for s in spans} == {"deterministic"}  # type: ignore[index]


def test_a_failed_ingestion_marks_its_spans_with_the_error_code(tmp_path: Path) -> None:
    exporter = InMemorySpanExporter()
    provider = build_tracer_provider(
        service_name="test", otlp_endpoint=None, traces_exporter=None, exporter=exporter
    )
    app = create_app(deterministic_settings(tmp_path / "runs"), tracer_provider=provider)
    files = uploads({"quote.xlsx": b"not a zip"})
    response = call(app, "POST", "/v1/extractions", files=files, data={"arm": "deterministic"})
    assert response.status_code == 415
    spans = {s.name: s for s in exporter.get_finished_spans()}
    assert set(spans) == {ROOT_NAME, "ingest"}
    for span in spans.values():
        assert (span.attributes or {})["error.type"] == "ingestion.not_zip"
        assert not span.events  # exceptions are never recorded with their messages


def test_spans_export_only_when_configured() -> None:
    quiet = build_tracer_provider(service_name="s", otlp_endpoint=None, traces_exporter=None)
    console = build_tracer_provider(service_name="s", otlp_endpoint=None, traces_exporter="console")
    processors = [p._active_span_processor._span_processors for p in (quiet, console)]
    assert [len(p) for p in processors] == [0, 1]
