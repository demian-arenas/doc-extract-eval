"""The three-tier escalation gate (SPEC §5.3).

Units are read from a `hybrid` run with a zero budget: the gate still lists
every unit it would send, in budget order, and nothing reaches the transport.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from itertools import pairwise

from doc_extract_eval.domain.enums import AbstainReason
from doc_extract_eval.domain.models import DocumentIR, EscalationUnit
from doc_extract_eval.extraction.gate import (
    ADDENDUM_PRIORITY,
    GATE_CONFIG,
    GateConfig,
    Unit,
    gate_config_sha,
    plan,
)
from doc_extract_eval.extraction.pipeline import execute_arm
from tests.det_support import addendum, build, by_line, config, hide, item_row, line, quote_sheet
from tests.llm_support import PRICING, Sentinel, client

CLEAN = (item_row(20, 8), item_row(21, 9))


def gate(ir: DocumentIR, arm: str = "hybrid") -> tuple[EscalationUnit, ...]:
    outcome = execute_arm(ir, config(arm, budget="0"), client(Sentinel()), pricing=PRICING)
    assert {u.outcome for u in outcome.result.escalation_units} <= {"budget_exceeded"}
    return outcome.result.escalation_units


def test_a_clean_package_escalates_nothing() -> None:
    assert gate(build(quote_sheet(item_row(3, 1), *CLEAN))) == ()


def test_tier_1_sends_every_visible_row_of_an_undetected_sheet() -> None:
    header = ("Pos.", "Part No.", "Remarks", "Qty")
    notes = quote_sheet(item_row(3, 1), hide(item_row(4, 2)), *CLEAN, name="Notes", header=header)
    [unit] = gate(build(notes))
    assert (unit.tier, unit.sheet) == ("sheet", "Notes")
    assert unit.rows == (1, 2, 3, 20, 21)  # the hidden row is never sent


def test_tier_2_sends_a_row_with_an_abstained_field_but_not_an_explicit_unanswerable() -> None:
    rows = (
        item_row(3, 1, lead=None),  # NOT_IN_SOURCE: escalates
        item_row(4, 2, price="POA", total="POA"),  # EXPLICIT_UNANSWERABLE only: exempt
        *CLEAN,
    )
    [unit] = gate(build(quote_sheet(*rows)))
    assert (unit.tier, unit.rows) == ("row", (3,))


def test_tier_3_sends_an_unconsumed_commercial_clause_only() -> None:
    text = addendum(
        "addendum-1.txt",
        "Pos. 1 – new quantity 6.",  # consumed by a deterministic op
        "The quantity of line 2 changes as agreed by phone.",  # commercial, unparsed
        "This notice forms part of the commercial offer.",  # not commercial
    )
    units = gate(build(quote_sheet(item_row(3, 1), item_row(4, 2), *CLEAN), texts=(text,)))
    residual = [u for u in units if u.tier == "addendum_residual"]
    [unit] = residual
    assert unit.clause is not None
    assert text.text[unit.clause.start : unit.clause.end].startswith("The quantity of line 2")
    assert unit.rule_f2 == ADDENDUM_PRIORITY
    # Tier 2 reads the base rows: line 2's own cells are complete, so only the clause goes.
    assert units == (unit,)


def test_units_go_addendum_first_then_by_descending_rule_f2_with_position_ties() -> None:
    first = quote_sheet(
        item_row(3, 1, lead=None),  # one null field
        item_row(4, 2, uom="zz"),  # unrecognized unit: a higher score
        item_row(5, 3, lead=None),  # ties with row 3
        *CLEAN,
    )
    second = quote_sheet(item_row(3, 4, lead=None), *CLEAN, name="Spares", position=1)
    text = addendum("addendum-1.txt", "The quantity of line 9 changes as agreed by phone.")
    units = gate(build(first, second, texts=(text,)))
    order = [(u.tier, u.sheet, u.rows) for u in units]
    assert order[0][0] == "addendum_residual"
    rows = [u for u in units if u.tier == "row"]
    assert (rows[0].sheet, rows[0].rows) == ("Quote", (4,))  # highest rule_F2 first
    assert all(a.rule_f2 >= b.rule_f2 for a, b in pairwise(rows))
    tied = [(u.sheet, u.rows) for u in rows if u.rule_f2 == rows[-1].rule_f2]
    assert tied == sorted(tied, key=lambda t: (t[0] != "Quote", t[1]))  # sheet position, then row


def test_a_zero_budget_abstains_escalated_fields_as_budget_exceeded() -> None:
    ir = build(quote_sheet(item_row(3, 1, lead=None), *CLEAN))
    outcome = execute_arm(ir, config("hybrid", budget="0"), client(Sentinel()), pricing=PRICING)
    assert outcome.status == "partial"
    item = by_line(outcome.result.line_items)["1"]
    assert item.lead_time_days.abstain_reason is AbstainReason.BUDGET_EXCEEDED
    assert item.quantity.value == 2  # a deterministic value is kept


def unit(name: str, score: str) -> Unit:
    return Unit(name, "row", "quote.xlsx", "Quote", (1,), None, Decimal(score), (1, 0, 1))


def test_plan_admits_greedily_in_order_and_later_units_may_still_fit() -> None:
    costs = {"big": Decimal("0.6"), "huge": Decimal("0.9"), "small": Decimal("0.3")}

    def cost(selected: Sequence[Unit]) -> Decimal:
        return sum((costs[u.unit_id] for u in selected), Decimal(0))

    ordered = (unit("big", "9"), unit("huge", "8"), unit("small", "1"))
    sent, skipped = plan(ordered, cost, Decimal(1))
    assert [u.unit_id for u in sent] == ["big", "small"]
    assert [u.unit_id for u in skipped] == ["huge"]


def test_gate_config_sha_covers_the_floor_and_the_weights() -> None:
    assert gate_config_sha() == GATE_CONFIG.sha
    assert GateConfig(header_confidence_floor=Decimal("0.900")).sha != GATE_CONFIG.sha
    weights = {**GATE_CONFIG.f2_weights, "has_null_fields": 5}
    assert GateConfig(f2_weights=weights).sha != GATE_CONFIG.sha


def test_a_note_row_is_not_an_escalated_row() -> None:
    rows = (line(3, desc="Fasteners and fixings"), item_row(4, 1), *CLEAN)
    assert gate(build(quote_sheet(*rows))) == ()
