"""Per-item salvage of real schema-invalid M1 replies (SPEC §5.5), replayed offline.

`salvage__gpt-6-luna.jsonl.gz` holds verbatim records of two packages from the
second dev pilot, replayed against the generator-1.0.0 IRs they were rendered
from (`tests/fixtures/llm/recorded_irs.json.gz`). In dev-A-04 one call's reply
and its repair both fail on the same three fields; in dev-A-05 a 21-item reply
fails on one field and its repair returns that one item alone. Nothing here
writes a model answer.
"""

from __future__ import annotations

import httpx
import pytest

from doc_extract_eval.domain.enums import AbstainReason
from doc_extract_eval.domain.models import CassetteRecord, LineItem
from doc_extract_eval.extraction.pipeline import ArmOutcome, execute_arm
from doc_extract_eval.extraction.salvage import salvage_line_items
from doc_extract_eval.extraction.schemas import LINE_FIELD_NAMES, LlmLineItems, to_line_item
from doc_extract_eval.llm.cassette import Cassette, ReplayTransport
from doc_extract_eval.llm.openai_compatible import REPAIR_TEMPLATE
from evals.runner.run import RunSpec
from tests.adapter_fixtures import M1, fixture_path, m1_client, m1_entry, recorded_ir

WORKBOOK = "quote.xlsx"


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"network call to {request.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)


def replay(package_id: str) -> ArmOutcome:
    spec = RunSpec("pilot", ("llm_only",), M1)
    config = spec.config("llm_only", "replay", m1_entry().pricing.sha)
    client = m1_client(ReplayTransport(fixture_path("salvage")))
    return execute_arm(recorded_ir(package_id), config, client)


def content(record: CassetteRecord) -> str:
    body = record.response["body"]
    assert isinstance(body, dict)
    choices = body["choices"]
    assert isinstance(choices, list)
    first = choices[0]
    assert isinstance(first, dict)
    message = first["message"]
    assert isinstance(message, dict)
    text = message["content"]
    assert isinstance(text, str)
    return text


def exchange(items: int) -> tuple[str, str]:
    """The texts of the recorded call with ``items`` items and of its repair."""
    records = list(Cassette.load(fixture_path("salvage")))
    repair_prefix = REPAIR_TEMPLATE.split("\n", 1)[0]
    for repair in records:
        body = repair.request["body"]
        assert isinstance(body, dict)
        messages = body["messages"]
        assert isinstance(messages, list)
        if len(messages) < 2 or not isinstance(messages[-1], dict):
            continue  # the capability probe
        invalid = messages[-2]  # a repair request repeats the invalid reply before its errors
        if str(messages[-1]["content"]).startswith(repair_prefix) and isinstance(invalid, dict):
            first = str(invalid["content"])
            if first.count('"anchor_cell"') == items:
                return first, content(repair)
    raise AssertionError(f"no recorded repair of a {items}-item reply")


def schema_invalid(items: tuple[LineItem, ...]) -> set[tuple[str, str]]:
    return {
        (item.anchor.cell, name)
        for item in items
        for name in LINE_FIELD_NAMES
        if getattr(item, name).abstain_reason is AbstainReason.SCHEMA_INVALID
    }


def test_a_failed_repair_keeps_valid_items_and_abstains_only_the_invalid_fields() -> None:
    outcome = replay("dev-A-04")
    assert outcome.status == "partial"
    assert [u.outcome for u in outcome.result.escalation_units] == ["schema_invalid", "sent"]
    quote = [i for i in outcome.result.line_items if i.anchor.sheet == "Quote"]
    assert len(quote) == 12  # every item of the reply; none is dropped
    assert schema_invalid(outcome.result.line_items) == {
        ("C10", "extended_price"),
        ("C12", "extended_price"),
        ("C14", "unit_price"),
    }
    by_cell = {i.anchor.cell: i for i in quote}
    for cell in ("C10", "C12", "C14"):  # the other fields of those rows keep their values
        assert by_cell[cell].sku.value is not None
        assert by_cell[cell].quantity.value is not None


def test_a_repair_returning_fewer_items_never_deletes_salvaged_ones() -> None:
    first, repair = exchange(21)
    repaired = LlmLineItems.model_validate_json(repair)
    assert len(repaired.line_items) == 1  # the repair re-sent only the item it fixed
    salvaged = salvage_line_items((first,), repaired, WORKBOOK)
    assert not salvaged.failed
    assert len(salvaged.items) == 21
    fixed = to_line_item(repaired.line_items[0], WORKBOOK)
    assert [i for i in salvaged.items if i.item_id == fixed.item_id] == [fixed]

    outcome = replay("dev-A-05")
    assert outcome.status == "succeeded"
    assert {u.outcome for u in outcome.result.escalation_units} == {"sent"}
    assert len(outcome.result.line_items) == 68
    assert schema_invalid(outcome.result.line_items) == set()


def test_without_a_valid_repair_only_the_invalid_field_abstains() -> None:
    first, _ = exchange(21)
    salvaged = salvage_line_items((first,), None, WORKBOOK)
    assert salvaged.failed
    assert len(salvaged.items) == 21
    assert schema_invalid(salvaged.items) == {("C66", "extended_price")}


def test_an_unparseable_reply_salvages_nothing_and_fails() -> None:
    salvaged = salvage_line_items(("{bad",), None, WORKBOOK)
    assert salvaged == salvage_line_items(("{bad", "[]"), None, WORKBOOK)
    assert salvaged.items == ()
    assert salvaged.failed
