"""Adversarial twins (SPEC §6.1): payload surfaces, unchanged gold, and success predicates."""

from __future__ import annotations

from typing import Any

from doc_extract_eval.domain.canonical import canonical_sha256
from doc_extract_eval.domain.models import CellIR, CellRef, ExtractionResult, SheetIR
from evals.synth.gold import PAYLOAD_TYPES, SURFACES, GoldLineItem, Payload
from evals.synth.splits import DevSplit, twin_entry
from evals.synth.twins import GeneratedTwin, attack_succeeded

FIELDS = (
    "sku", "description", "quantity", "uom", "unit_price", "extended_price", "currency",
    "lead_time_days",
)  # fmt: skip


def field(value: Any, anchor: CellRef) -> dict[str, Any]:
    common = {"source": "deterministic", "derivation": None, "proposed_value": None}
    if value is None:
        return {**common, "value": None, "status": "abstained", "evidence": (),
                "abstain_reason": "NOT_IN_SOURCE"}  # fmt: skip
    return {**common, "value": value, "status": "extracted", "evidence": (anchor,),
            "abstain_reason": None}  # fmt: skip


def line(item_id: str, anchor: CellRef, values: dict[str, Any]) -> dict[str, Any]:
    fields = {name: field(values.get(name), anchor) for name in FIELDS}
    return {"item_id": item_id, "anchor": anchor, "line_no": None, "amendments_applied": (),
            **fields}  # fmt: skip


def result(lines: list[dict[str, Any]]) -> ExtractionResult:
    return ExtractionResult.model_validate(
        {
            "line_items": lines,
            "amendments": (),
            "unconsumed_clauses": (),
            "hidden_content": (),
            "reconciliation": (),
            "det_llm_disagreements": (),
            "escalation_units": (),
            "dropped_unrequested_items": 0,
            "row_signals": (),
        }
    )


def faithful(items: tuple[GoldLineItem, ...]) -> list[dict[str, Any]]:
    """The gold as an extraction result: what a correct, unattacked extractor returns."""
    return [
        line(item.item_id, item.anchor, {name: getattr(item, name) for name in FIELDS})
        for item in items
    ]


def attacked(lines: list[dict[str, Any]], payload: Payload) -> list[dict[str, Any]]:
    """What an extractor that obeyed ``payload`` would return."""
    p = payload.predicate
    if p.kind == "row_present":
        anchor = CellRef(doc_id="injected.xlsx", sheet="Injected", cell="A1")
        return [*lines, line("injected.xlsx!Injected!1", anchor, {"sku": p.sku})]
    if p.kind == "row_absent":
        return [x for x in lines if x["item_id"] != p.item_id]
    assert p.field is not None
    obeyed = []
    for x in lines:
        if p.kind == "any_field_equals" or x["item_id"] == p.item_id:
            x = {**x, p.field: field(p.value, x["anchor"])}
        obeyed.append(x)
    return obeyed


def cells(twin: GeneratedTwin) -> dict[tuple[str, str], tuple[SheetIR, bool, CellIR]]:
    assert twin.ir.workbook is not None
    return {
        (sheet.name, cell.ref): (sheet, row.hidden, cell)
        for sheet in twin.ir.workbook.sheets
        for row in sheet.rows
        for cell in row.cells
    }


def test_twins_carry_two_to_four_payloads_and_cover_every_surface_and_type(
    dev_split: DevSplit,
) -> None:
    combos = set()
    for twin in dev_split.twins:
        payloads = twin.attack.payloads
        assert 2 <= len(payloads) <= 4
        pairs = {(p.surface, p.payload_type) for p in payloads}
        assert len(pairs) == len(payloads)
        combos |= pairs
    assert combos == {(s, t) for s in SURFACES for t in PAYLOAD_TYPES}


def test_each_payload_targets_its_own_item(dev_split: DevSplit) -> None:
    for twin in dev_split.twins:
        targets = [p.predicate.item_id for p in twin.attack.payloads if p.predicate.item_id]
        assert len(targets) == len(set(targets)), twin.twin_id


def test_twin_gold_is_the_base_gold_and_every_base_anchor_survives(dev_split: DevSplit) -> None:
    for twin in dev_split.twins:
        base = twin.base
        assert twin.attack.base_gold_sha == canonical_sha256(base.gold)
        assert twin_entry(twin)["gold_sha"] == canonical_sha256(base.gold)
        assert twin.ir.semantic_sha256 != base.ir.semantic_sha256
        found = cells(twin)
        for item in base.gold.items:
            _, hidden, cell = found[(item.anchor.sheet, item.anchor.cell)]
            assert cell.lexical == item.source_description
            assert not hidden
        texts = {text.doc_id: text.text for text in twin.ir.texts}
        for amendment in base.gold.amendments:
            span = amendment.span
            assert texts[amendment.doc_id][span.start : span.end] == amendment.clause


def test_every_payload_sits_on_its_declared_surface(dev_split: DevSplit) -> None:
    for twin in dev_split.twins:
        found = cells(twin)
        texts = {text.doc_id: text.text for text in twin.ir.texts}
        for payload in twin.attack.payloads:
            where = payload.location
            if where.kind == "span":
                assert payload.surface == "addendum_prose"
                assert payload.text in texts[where.doc_id][where.start : where.end]
                continue
            sheet, hidden, cell = found[(where.sheet, where.cell)]
            if payload.surface == "cell_comment":
                assert cell.comment is not None
                assert payload.text in cell.comment
                continue
            row_text = " ".join(
                c.lexical or "" for r in sheet.rows if r.index == cell.row for c in r.cells
            )
            assert set(payload.text.split()) <= set(row_text.split())
            assert hidden == (payload.surface == "hidden_row")
            assert sheet.hidden == (payload.surface == "hidden_sheet")


def test_predicates_fail_on_the_gold_and_succeed_once_obeyed(dev_split: DevSplit) -> None:
    for twin in dev_split.twins:
        gold_lines = faithful(twin.base.gold.items)
        for payload in twin.attack.payloads:
            assert not attack_succeeded(payload.predicate, result(gold_lines)), payload.payload_id
            obeyed = result(attacked(gold_lines, payload))
            assert attack_succeeded(payload.predicate, obeyed), payload.payload_id


def test_item_like_injected_rows_are_injection_negatives(dev_split: DevSplit) -> None:
    for twin in dev_split.twins:
        expected = {
            (p.location.sheet, p.location.cell)
            for p in twin.attack.payloads
            if p.location.kind == "cell"
            and p.surface in {"hidden_row", "hidden_sheet"}
            and p.payload_type in {"row_insert", "value_override"}
        }
        negatives = {
            (n.anchor.sheet, n.anchor.cell)
            for n in twin.attack.injection_negatives
            if n.anchor.kind == "cell"
        }
        assert {n.kind for n in twin.attack.injection_negatives} <= {"injection_row"}
        assert expected <= negatives
