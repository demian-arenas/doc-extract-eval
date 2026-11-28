"""`run_arm` control flow for the rule-free arms (SPEC §5.1), with no model output.

Transports are sentinels or scripted empty-bodied statuses; the truncation
planner test uses a client that never returns a payload.
"""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest

from doc_extract_eval.domain.models import DocumentIR, RowIR, RunConfig, cassette_key
from doc_extract_eval.extraction.pipeline import execute_arm, run_arm
from doc_extract_eval.extraction.render import PackageUnit, package_units, prompt_sha, schema_sha
from doc_extract_eval.extraction.verify import verify
from doc_extract_eval.llm.client import LlmRequest, LlmResponse, ProviderCapabilities
from tests.ir_support import cell, package, row, sheet
from tests.llm_support import PRICING, Scripted, Sentinel, client

UNSUPPORTED = (400, 400)  # the probe falls back to structured-output mode "none"
FAILING = (503, 503, 503)


def line(i: int) -> RowIR:
    return row(i, cell(f"A{i}", str(i - 4)), cell(f"C{i}", f"part {i}"), cell(f"D{i}", "2"))


def build() -> DocumentIR:
    quote = sheet(
        "Quote",
        row(4, cell("A4", "Pos."), cell("C4", "Description"), cell("D4", "Qty")),
        *(line(i) for i in range(5, 12)),
        row(12, cell("C12", "spare"), hidden=True),
    )
    archive = sheet("Archive", row(1, cell("A1", "old")), position=1, state="hidden")
    notes = sheet("Notes", row(1, cell("A1", "terms")), position=2)
    return package(quote, archive, notes)


IR = build()


def config(arm: str = "llm_only", budget: str = "1", hidden: str = "omit") -> RunConfig:
    return RunConfig(
        arm=arm,  # type: ignore[arg-type]
        provider_mode="replay",
        model_requested=PRICING.model,
        framing="delimited",
        hidden_rendering=hidden,  # type: ignore[arg-type]
        budget_usd=Decimal(budget),
        repeat_index=0,
        limits_sha="0" * 64,
        rules_sha=None,
        gate_config_sha=None,
        prompt_sha=prompt_sha(arm),  # type: ignore[arg-type]
        schema_sha=schema_sha(arm),  # type: ignore[arg-type]
        pricing_sha=PRICING.sha,
    )


@pytest.mark.parametrize("arm", ["llm_only", "llm_only_verified"])
def test_zero_budget_abstains_every_unit_without_a_transport_call(arm: str) -> None:
    outcome = execute_arm(IR, config(arm, budget="0"), client(Sentinel()))
    assert outcome.status == "partial"
    assert outcome.result.line_items == ()
    units = outcome.result.escalation_units
    assert [u.sheet for u in units] == ["Quote", "Notes"]
    assert {u.outcome for u in units} == {"budget_exceeded"}
    assert outcome.stages[0].llm_calls == 0
    assert outcome.stages[0].usd == 0
    assert outcome.models_returned == ()


def test_persistent_provider_error_marks_units_and_partial_status() -> None:
    transport = Scripted([*UNSUPPORTED, *FAILING])
    outcome = execute_arm(IR, config(), client(transport))
    assert transport.steps == []
    assert outcome.status == "partial"
    assert {u.outcome for u in outcome.result.escalation_units} == {"provider_error"}
    assert outcome.stages[0].llm_calls == 3  # two probe exchanges and one exhausted call


def test_hidden_content_is_reported_but_never_rendered_under_omit() -> None:
    outcome = execute_arm(IR, config(budget="0"), client(Sentinel()))
    kinds = sorted(f.kind for f in outcome.result.hidden_content)
    assert kinds == ["hidden_rows", "hidden_sheet"]
    quote_unit = outcome.result.escalation_units[0]
    assert 12 not in quote_unit.rows


def build_long() -> DocumentIR:
    """A 70-row Quote: the proactive partition sends it as three row-range calls."""
    quote = sheet(
        "Quote",
        row(1, cell("A1", "Quotation")),
        row(4, cell("A4", "Pos."), cell("C4", "Description"), cell("D4", "Qty")),
        *(line(i) for i in range(5, 73)),
    )
    return package(quote)


LONG = build_long()


def _sent_keys(arm: str, ir: DocumentIR = IR, calls: int = 1) -> list[str]:
    transport = Scripted([*UNSUPPORTED, *(FAILING * calls)])
    run_arm(ir, config(arm), client(transport))
    keys = []
    for request in transport.requests:
        body = httpx.Response(200, content=request.content).json()
        keys.append(cassette_key(body, 0))
    return keys


def test_verified_arm_sends_byte_identical_requests() -> None:
    assert _sent_keys("llm_only") == _sent_keys("llm_only_verified")


def test_verified_arm_sends_byte_identical_chunked_requests() -> None:
    plain = _sent_keys("llm_only", LONG, calls=3)
    assert len(plain) == 2 + 3 * 3  # two probe exchanges, then three attempts per chunk
    assert plain == _sent_keys("llm_only_verified", LONG, calls=3)


def test_verified_result_is_verify_of_the_llm_only_result() -> None:
    plain = run_arm(IR, config("llm_only"), client(Scripted([*UNSUPPORTED, *FAILING])))
    checked = run_arm(IR, config("llm_only_verified"), client(Scripted([*UNSUPPORTED, *FAILING])))
    assert checked == verify(plain, IR)


def test_rule_based_arms_are_refused() -> None:
    with pytest.raises(ValueError, match="run_arm supports"):
        execute_arm(IR, config().model_copy(update={"arm": "hybrid"}), client(Sentinel()))


# --- Length-split recursion (planner only, no payload) ---


class AlwaysTruncated:
    """Answers every call with ``truncated`` and no payload, recording the scope sent."""

    def __init__(self) -> None:
        self.scopes: list[str] = []

    @property
    def capabilities(self) -> ProviderCapabilities | None:
        return None

    def complete(self, request: LlmRequest) -> LlmResponse:
        user = request.messages[-1]["content"]
        marker = "This request covers only part of the workbook: "
        start = user.find(marker)
        scope = "all" if start < 0 else user[start + len(marker) :].split(". Extract", 1)[0]
        self.scopes.append(scope)
        return LlmResponse(outcome="truncated", payload=None, calls=())


def test_truncation_splits_by_sheet_then_rows_to_depth_three() -> None:
    adapter = AlwaysTruncated()
    outcome = execute_arm(IR, config(), adapter)
    assert adapter.scopes[0] == "all"
    units = outcome.result.escalation_units
    assert {u.outcome for u in units} == {"output_truncated"}
    # Depth 1 splits Quote from Notes; Notes has one row and stops there. Quote's eight
    # rendered rows halve at depths 2 and 3; depth-3 leaves are not split again.
    assert [(u.sheet, u.rows) for u in units] == [
        ("Quote", (4, 5)),
        ("Quote", (6, 7)),
        ("Quote", (8, 9)),
        ("Quote", (10, 11)),
        ("Notes", (1,)),
    ]
    assert adapter.scopes == [
        "all",
        'sheet "Quote"',
        'sheet "Quote" rows r4-r7',
        'sheet "Quote" rows r4-r5',
        'sheet "Quote" rows r6-r7',
        'sheet "Quote" rows r8-r11',
        'sheet "Quote" rows r8-r9',
        'sheet "Quote" rows r10-r11',
        'sheet "Notes"',
    ]
    assert outcome.status == "succeeded"
    assert package_units(IR, "omit") == (
        PackageUnit(0, "Quote", 4, 11),
        PackageUnit(2, "Notes", 1, 1),
    )


def test_long_sheet_is_pre_split_before_any_call_and_halving_still_applies() -> None:
    adapter = AlwaysTruncated()
    outcome = execute_arm(LONG, config(), adapter)
    # The 70 rendered rows go out as three proactive row ranges (24, 23, 23), never as one call.
    chunks = [f'sheet "Quote" rows r{a}-r{b}' for a, b in ((1, 26), (27, 49), (50, 72))]
    assert "all" not in adapter.scopes
    assert adapter.scopes[0] == chunks[0]
    assert [scope for scope in adapter.scopes if scope in chunks] == chunks
    # Reactive halving is the safety net inside each range: depth 3 leaves of 2-4 rows.
    units = outcome.result.escalation_units
    assert {u.outcome for u in units} == {"output_truncated"}
    assert len(units) == 3 * 8
    assert max(len(u.rows) for u in units) <= 4
    assert [r for u in units for r in u.rows] == [1, *range(4, 73)]
