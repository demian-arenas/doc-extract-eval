"""The adapter against M1's real recorded responses, replayed offline (SPEC §5.5, AC #13).

Each test replays a cassette that `tests/live/test_record_adapter_fixtures.py`
recorded from the provider, through the same scenario, with the network refused.
"""

from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest
from pydantic import JsonValue, ValidationError

from doc_extract_eval.domain.models import CassetteRecord
from doc_extract_eval.extraction.render import package_calls, package_units, unit_rows
from doc_extract_eval.llm.budget import cost_usd
from doc_extract_eval.llm.cassette import Cassette, ReplayTransport
from doc_extract_eval.llm.client import ProviderCapabilities
from doc_extract_eval.llm.openai_compatible import (
    PROBE_SCHEMA,
    REPAIR_TEMPLATE,
    OpenAICompatibleClient,
    validation_errors,
)
from doc_extract_eval.llm.usage import openai_usage
from tests.adapter_fixtures import (
    LENGTH_MAX_OUTPUT_TOKENS,
    M1,
    PROBE_REPEAT,
    REPAIR_TASK,
    USAGE_REPEATS,
    Answer,
    Quantity,
    fixture_path,
    length,
    m1_client,
    m1_entry,
    package_ir,
    probe,
    repair,
    usage,
)

M1_CAPABILITIES = ProviderCapabilities(
    strict_json_schema=True,
    json_object_fallback=False,
    reports_cached_tokens=True,
    reports_reasoning_tokens=True,
    model_returned=M1,
    structured_output_mode="json_schema",
)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"network call to {request.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)


def replayed(name: str) -> OpenAICompatibleClient:
    return m1_client(ReplayTransport(fixture_path(name)))


def records(name: str) -> list[CassetteRecord]:
    return list(Cassette.load(fixture_path(name)))


def choice(record: CassetteRecord) -> dict[str, JsonValue]:
    body = record.response["body"]
    assert isinstance(body, dict)
    assert isinstance(body["choices"], list)
    first = body["choices"][0]
    assert isinstance(first, dict)
    return first


def content(record: CassetteRecord) -> str:
    message = choice(record)["message"]
    assert isinstance(message, dict)
    assert isinstance(message["content"], str)
    return message["content"]


PARTIAL = "This request covers only part of the workbook: "


def last_message(record: CassetteRecord) -> str:
    body = record.request["body"]
    assert isinstance(body, dict)
    sent = body["messages"]
    assert isinstance(sent, list)
    last = sent[-1]
    assert isinstance(last, dict)
    assert isinstance(last["content"], str)
    return last["content"]


def is_probe(record: CassetteRecord) -> bool:
    body = record.request["body"]
    assert isinstance(body, dict)
    response_format = body.get("response_format")
    return isinstance(response_format, dict) and response_format.get("json_schema") == {
        "name": "probe",
        "strict": True,
        "schema": PROBE_SCHEMA,
    }


def test_capability_probe_detects_strict_schema_and_usage_reporting() -> None:
    client = replayed("probe")
    response = probe(client, ())
    assert (response.outcome, response.payload) == ("ok", Answer(ok=True))
    assert [call.kind for call in response.calls] == ["probe", "call"]
    assert client.capabilities == M1_CAPABILITIES
    [probe_record] = [r for r in records("probe") if is_probe(r)]
    assert (probe_record.repeat_index, probe_record.model_returned) == (0, M1)
    [call_record] = [r for r in records("probe") if not is_probe(r)]
    assert call_record.repeat_index == PROBE_REPEAT


def test_real_length_truncation_splits_by_sheet_then_row_range_to_depth_three() -> None:
    recorded = [r for r in records("length") if not is_probe(r)]
    truncated = [r for r in recorded if choice(r)["finish_reason"] == "length"]
    assert truncated
    assert len(truncated) < len(recorded)
    for record in truncated:
        assert record.usage.completion_tokens == LENGTH_MAX_OUTPUT_TOKENS

    outcome = length(replayed("length"), ())
    units = outcome.result.escalation_units
    ir = package_ir()
    assert ir.workbook is not None
    calls = package_calls(ir, "omit")
    assert len(calls) == 2  # the proactive partition: [Quote, Options] and [Consumables]
    # No recorded request covers the whole package: halving starts from each partition call.
    assert all(PARTIAL in last_message(r) for r in recorded)
    rendered = {
        (unit.sheet, row)
        for unit in package_units(ir, "omit")
        for row in unit_rows(ir, unit, "omit")
    }
    covered = [(unit.sheet, row) for unit in units for row in unit.rows]
    assert len(covered) == len(set(covered))
    assert set(covered) == rendered
    assert len(calls) < len(units) <= 2**3 * len(calls)
    by_outcome = {unit.outcome for unit in units}
    assert by_outcome == {"sent", "output_truncated"}
    # Persistent truncation at depth 3 halved one sheet by row range, then abstained.
    split_sheets = [u.sheet for u in units if u.outcome == "output_truncated"]
    assert len(split_sheets) == 2
    assert len(set(split_sheets)) == 1
    # Items merge across calls once per (sheet, row), in canonical order, inside a sent unit.
    items = outcome.result.line_items
    assert items
    position = {sheet.name: sheet.position for sheet in ir.workbook.sheets}
    order = [(position[i.anchor.sheet], i.anchor.row) for i in items]
    assert order == sorted(set(order))
    sent = {(u.sheet, row) for u in units if u.outcome == "sent" for row in u.rows}
    assert {(i.anchor.sheet, i.anchor.row) for i in items} <= sent
    assert outcome.stages[0].llm_calls == len(records("length"))


def messages(record: CassetteRecord) -> list[JsonValue]:
    body = record.request["body"]
    assert isinstance(body, dict)
    assert isinstance(body["messages"], list)
    return body["messages"]


def test_real_invalid_reply_gets_exactly_one_repair_with_its_errors() -> None:
    response = repair(replayed("repair"), ())
    assert [call.kind for call in response.calls] == ["probe", "call", "repair"]
    assert response.outcome == "ok"
    assert isinstance(response.payload, Quantity)
    assert response.payload.quantity.value == "12"
    assert response.payload.quantity.evidence

    task = {"role": "user", "content": REPAIR_TASK}
    [first] = [r for r in records("repair") if messages(r) == [task]]
    invalid = content(first)
    with pytest.raises(ValidationError, match="needs at least one evidence citation") as caught:
        Quantity.model_validate_json(invalid)
    [second] = [r for r in records("repair") if len(messages(r)) == 3]
    assert messages(second) == [
        task,
        {"role": "assistant", "content": invalid},
        {"role": "user", "content": REPAIR_TEMPLATE.format(errors=validation_errors(caught.value))},
    ]


def test_m1_usage_maps_cached_and_reasoning_tokens_to_cost() -> None:
    pricing = m1_entry().pricing
    for record in records("usage"):
        body = record.response["body"]
        assert isinstance(body, dict)
        assert openai_usage(body) == record.usage
        assert record.usage.reasoning_tokens <= record.usage.completion_tokens
        assert cost_usd(record.usage, pricing) == record.cost_usd
    calls = [r for r in records("usage") if not is_probe(r)]
    assert all(r.usage.cached_prompt_tokens > 0 and r.usage.reasoning_tokens > 0 for r in calls)
    # Repeat 0, first partition call: 3 uncached input tokens at 0.10, 3,282 cached at 0.01,
    # and 6,249 completion tokens (reasoning included, billed once) at 0.50 USD per 1M tokens.
    [first] = [
        r
        for r in calls
        if r.repeat_index == 0
        and len(messages(r)) == 2
        and 'sheet "Quote"; sheet "Options"' in last_message(r)
    ]
    assert (first.usage.prompt_tokens, first.usage.cached_prompt_tokens) == (3285, 3282)
    assert first.usage.completion_tokens == 6249
    assert first.cost_usd == Decimal("0.00315762")

    outcomes = usage(replayed("usage"), ())
    assert len(outcomes) == USAGE_REPEATS
    for repeat, outcome in enumerate(outcomes):
        stage = outcome.stages[0]
        # Repeat 0 pays the probe; both repeats send every partition call (and any repair).
        sent = [r for r in records("usage") if r.repeat_index == repeat]
        assert stage.llm_calls == len(sent)
        assert stage.cached_prompt_tokens == sum(r.usage.cached_prompt_tokens for r in sent)
        assert stage.reasoning_tokens == sum(r.usage.reasoning_tokens for r in sent)
        assert stage.usd == sum((r.cost_usd for r in sent), Decimal(0))
        assert outcome.models_returned == (M1,)


def test_fixtures_hold_no_credentials_or_endpoint() -> None:
    for name in ("probe", "length", "repair", "usage"):
        for record in records(name):
            text = json.dumps(record.model_dump(mode="json"))
            assert "authorization" not in text.lower()
            assert "api.openai.com" not in text
            assert record.request["endpoint"] == "/chat/completions"
