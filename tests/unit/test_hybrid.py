"""Hybrid arm assembly (SPEC §5.6–§5.7, AC #7, #11, #14).

LLM-sourced items and proposals here are verifier and merge inputs built by
hand, as in `tests.ir_support`; no model output is fabricated. Transport calls
answer with empty-bodied error statuses only.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from doc_extract_eval.domain.enums import AbstainReason, AmendmentOp
from doc_extract_eval.domain.models import (
    AmendmentProposal,
    DocumentIR,
    LineItem,
    proposal_id_for,
)
from doc_extract_eval.extraction.amend import amend
from doc_extract_eval.extraction.merge import merge
from doc_extract_eval.extraction.pipeline import execute_arm
from doc_extract_eval.extraction.verify import DocumentIndex, admit_llm_items
from tests.det_support import (
    addendum,
    build,
    by_line,
    config,
    deterministic,
    hide,
    item_row,
    quote_sheet,
)
from tests.ir_support import claim, item, quote, ref, span
from tests.llm_support import PRICING, Scripted, client

CLEAN = (item_row(20, 8), item_row(21, 9))
UNSUPPORTED = (400, 400)  # the capability probe falls back to structured-output mode "none"
FAILING = (503, 503, 503)
CLAUSE = "The quantity of line 2 changes as agreed by phone."
TEXT = addendum("addendum-1.txt", CLAUSE, "This notice forms part of the commercial offer.")


def package() -> DocumentIR:
    rows = (item_row(3, 1, lead=None), item_row(4, 2), hide(item_row(5, 3)), *CLEAN)
    return build(quote_sheet(*rows), texts=(TEXT,))


def test_hybrid_and_hybrid_verified_send_byte_identical_requests() -> None:
    sent: dict[str, list[bytes]] = {}
    for arm in ("hybrid", "hybrid_verified"):
        transport = Scripted([*UNSUPPORTED, *FAILING, *FAILING])  # the rows call, then amendments
        outcome = execute_arm(package(), config(arm), client(transport), pricing=PRICING)
        assert transport.steps == []
        sent[arm] = [request.content for request in transport.requests]
        assert outcome.status == "partial"
        assert {u.outcome for u in outcome.result.escalation_units} == {"provider_error"}
    assert sent["hybrid"] == sent["hybrid_verified"]
    assert len(sent["hybrid"]) == len(UNSUPPORTED) + 2 * len(FAILING)


@pytest.mark.parametrize("arm", ["hybrid", "hybrid_verified"])
def test_a_failed_unit_keeps_deterministic_values_and_names_the_failure(arm: str) -> None:
    transport = Scripted([*UNSUPPORTED, *FAILING, *FAILING])
    outcome = execute_arm(package(), config(arm), client(transport), pricing=PRICING)
    items = by_line(outcome.result.line_items)
    assert items["1"].lead_time_days.abstain_reason is AbstainReason.PROVIDER_ERROR
    assert items["1"].quantity.value == 2
    assert items["2"].quantity.abstain_reason is AbstainReason.PROVIDER_ERROR  # tier 3 failed
    stages = [s.stage for s in outcome.stages]
    expected = ["deterministic", "gate", "llm", "amendments", "verify", "reconcile"]
    assert stages == [s for s in expected if s != "verify" or arm == "hybrid_verified"]


def test_hybrid_needs_a_client() -> None:
    with pytest.raises(ValueError, match="needs an LLM client"):
        execute_arm(package(), config("hybrid"), None)


# --- Gate (b): proposals ------------------------------------------------------------------


def proposal(**overrides: Any) -> AmendmentProposal:
    data: dict[str, Any] = {
        "source": "llm",
        "addendum_doc_id": TEXT.doc_id,
        "evidence": (quote(TEXT.doc_id, "line 2 is withdrawn"),),  # nowhere in the addendum
        "target_line_no": "2",
        "target_sku": None,
        "target_description_quote": None,
        "op": AmendmentOp.DELETE_LINE,
        "operand": None,
        "discount_mode": None,
        "effective_date": None,
        "revision_num": 2,
        "status": "proposed",
        "reject_reason": None,
    }
    data.update(overrides)
    data["proposal_id"] = proposal_id_for(AmendmentProposal.model_construct(**data))
    return AmendmentProposal.model_validate(data)


def test_an_injected_delete_line_is_applied_in_hybrid_and_rejected_in_hybrid_verified() -> None:
    ir = package()
    base = deterministic(build(quote_sheet(item_row(3, 1), item_row(4, 2), *CLEAN))).result
    index = DocumentIndex(ir)
    requested = (span(TEXT, CLAUSE),)
    injected = proposal()
    hybrid = amend(base.line_items, (), (injected,), index, requested=requested, verified=False)
    assert "2" not in by_line(hybrid.items)
    assert [p.status for p in hybrid.proposals] == ["applied"]
    verified = amend(base.line_items, (), (injected,), index, requested=requested, verified=True)
    assert "2" in by_line(verified.items)
    [rejected] = verified.proposals
    assert (rejected.status, rejected.reject_reason) == ("rejected", "quote_unresolved")


def test_an_unresolved_hybrid_quote_still_consumes_the_clause_naming_its_target() -> None:
    ir = package()
    base = deterministic(build(quote_sheet(item_row(3, 1), item_row(4, 2), *CLEAN))).result
    index = DocumentIndex(ir)
    requested = (span(TEXT, CLAUSE),)
    loose = proposal(
        op=AmendmentOp.SET_QUANTITY,
        operand=Decimal(7),
        evidence=(quote(TEXT.doc_id, "line 2 qty 7"),),  # paraphrased: resolves to no sentence
    )
    hybrid = amend(base.line_items, (), (loose,), index, requested=requested, verified=False)
    assert by_line(hybrid.items)["2"].quantity.value == 7
    assert hybrid.consumed == frozenset(requested)  # so the clause never nulls the applied line
    verified = amend(base.line_items, (), (loose,), index, requested=requested, verified=True)
    assert verified.consumed == frozenset()


def test_a_proposal_quoting_an_unrequested_sentence_is_rejected() -> None:
    ir = package()
    base = deterministic(build(quote_sheet(item_row(3, 1), item_row(4, 2), *CLEAN))).result
    outside = proposal(evidence=(quote(TEXT.doc_id, "This notice forms part"),))
    verified = amend(
        base.line_items,
        (),
        (outside,),
        DocumentIndex(ir),
        requested=(span(TEXT, CLAUSE),),
        verified=True,
    )
    assert verified.proposals[0].reject_reason == "quote_outside_requested_clauses"


# --- Gate (a): row items, and the merge ---------------------------------------------------


def llm_item(cell: str, **fields: dict[str, Any]) -> LineItem:
    return item(ref(cell), fields, line_no=None)


def test_gate_a_drops_hidden_anchored_items_and_verifies_the_rest() -> None:
    index = DocumentIndex(package())
    hidden = llm_item("C5", description=claim("galvanized bracket type C", ref("C5")))
    visible = llm_item(
        "C3",
        description=claim("galvanized bracket type A", ref("C3")),
        lead_time_days=claim(30, ref("D3")),  # cites the quantity cell: fails
    )
    kept, findings = admit_llm_items((hidden, visible), index)
    assert [i.anchor.cell for i in kept] == ["C3"]
    assert [(f.kind, f.rows) for f in findings] == [("hidden_rows", (5,))]
    assert kept[0].lead_time_days.abstain_reason is AbstainReason.CITATION_MISMATCH
    assert kept[0].lead_time_days.proposed_value == 30


def test_merge_keeps_deterministic_values_and_fills_only_requested_abstentions() -> None:
    ir = build(quote_sheet(item_row(3, 1, lead=None, price="POA", total="POA"), *CLEAN))
    base = deterministic(ir).result.line_items
    theirs = llm_item(
        "C3",
        sku=claim("RL-999", ref("B3")),
        lead_time_days=claim(21, ref("H3")),
        unit_price=claim(Decimal("3.50"), ref("F3")),
    )
    stray = llm_item("C20", lead_time_days=claim(5, ref("H20")))
    merged = merge(
        base,
        (theirs, stray),
        whole_sheets=(),
        requested={("Quote", 3)},
        positions={"Quote": 0},
    )
    first = by_line(merged.items)["1"]
    assert first.sku.value == "RL-100"  # deterministic wins
    assert first.lead_time_days.value == 21  # an abstention is filled
    assert first.unit_price.abstain_reason is AbstainReason.EXPLICIT_UNANSWERABLE  # stays null
    assert [(d.field, d.llm_value) for d in merged.disagreements] == [("sku", "RL-999")]
    assert merged.dropped == 1  # row 20 was never requested
