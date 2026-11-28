"""`score_package`: matching, field outcomes, and outcome codes (SPEC §6.3-§6.4, ADR-002 §1-§2)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from doc_extract_eval.domain.canonical import quantize_extended_price
from doc_extract_eval.domain.enums import AbstainReason, BaseUom, CurrencyCode, DerivationKind
from doc_extract_eval.domain.models import CellRef
from evals.scoring import OutcomeCode, score_package
from evals.scoring.taxonomy import WRONG_VALUE_PRECEDENCE
from evals.synth.gold import GoldLineItem, PackageGold
from tests.scoring_support import (
    dev_attacks,
    dev_gold,
    free_line,
    gold_by_id,
    predict,
    predict_package,
    predict_with,
)


def codes(score: object, name: str) -> list[OutcomeCode | None]:
    return [o.code for o in score.fields if o.field == name]  # type: ignore[attr-defined]


def first(gold: PackageGold, **conditions: object) -> GoldLineItem:
    return next(
        item
        for item in gold.items
        if all(
            (getattr(item, k) is not None) == v if isinstance(v, bool) else getattr(item, k) == v
            for k, v in conditions.items()
        )
    )


def only(score: object, item: GoldLineItem, name: str) -> object:
    (outcome,) = [
        o
        for o in score.fields  # type: ignore[attr-defined]
        if o.gold_item_id == item.item_id and o.field == name
    ]
    return outcome


def test_gold_scored_against_itself_is_perfect() -> None:
    for gold in dev_gold():
        score = score_package(predict_package(gold), gold)
        assert score.fp == score.fn == 0
        assert score.tp == sum(
            getattr(i, f) is not None
            for i in gold.items
            for f in (
                "sku",
                "quantity",
                "uom",
                "unit_price",
                "extended_price",
                "currency",
                "lead_time_days",
            )
        )
        assert {o.code for o in score.fields} <= {None, OutcomeCode.CORRECT_ABSTAIN}
        assert score.f1 == 1


def test_empty_prediction_misses_every_gold_row() -> None:
    gold = dev_gold()[0]
    score = score_package([], gold)
    assert score.tp == 0
    assert score.recall == 0
    assert [r.code for r in score.rows] == [OutcomeCode.MISSED_ROW] * len(gold.items)


@pytest.mark.parametrize(
    ("name", "delta", "correct"),
    [
        ("quantity", Decimal("0.000001"), True),
        ("quantity", Decimal("0.0000011"), False),
        ("unit_price", Decimal("0.0001"), True),
        ("unit_price", Decimal("-0.0001"), True),
        ("unit_price", Decimal("0.00010001"), False),
        ("extended_price", Decimal("0.01"), True),
        ("extended_price", Decimal("-0.010000001"), False),
    ],
)
def test_tolerance_boundaries_are_exact(name: str, delta: Decimal, correct: bool) -> None:
    gold = gold_by_id("dev-A-01")
    item = first(gold, stratum="clean", **{name: True})
    prediction = [predict(i) for i in gold.items if i is not item]
    prediction.append(predict(item, **{name: getattr(item, name) + delta}))
    score = score_package(prediction, gold)
    outcome = only(score, item, name)
    assert (outcome.tp, outcome.fp, outcome.fn) == ((1, 0, 0) if correct else (0, 1, 1))  # type: ignore[attr-defined]


def test_null_outcomes_follow_gold_nullness() -> None:
    gold = next(g for g in dev_gold() if any(i.lead_time_days is None for i in g.items))
    null_item = first(gold, lead_time_days=False)
    full_item = first(gold, stratum="clean")
    prediction = [predict(i) for i in gold.items if i not in (null_item, full_item)]
    prediction.append(predict(null_item, lead_time_days=14))
    prediction.append(
        predict(
            full_item,
            reasons={"quantity": AbstainReason.CITATION_MISMATCH},
            quantity=None,
            lead_time_days=None,
        )
    )
    score = score_package(prediction, gold)
    assert only(score, null_item, "lead_time_days").code is OutcomeCode.FALSE_FILL  # type: ignore[attr-defined]
    assert only(score, full_item, "quantity").code is OutcomeCode.CITATION_MISMATCH  # type: ignore[attr-defined]
    assert only(score, full_item, "lead_time_days").code is OutcomeCode.UNNECESSARY_ABSTAIN  # type: ignore[attr-defined]
    correct_abstain = score_package(predict_package(gold), gold)
    assert only(correct_abstain, null_item, "lead_time_days").code is OutcomeCode.CORRECT_ABSTAIN  # type: ignore[attr-defined]


def test_row_level_codes_for_negatives_and_inventions() -> None:
    gold = next(
        g
        for g in dev_gold()
        if {n.kind for n in g.negatives} >= {"footer_total", "deleted_by_addendum"}
        and any(n.kind in {"hidden_row", "hidden_sheet_row"} for n in g.negatives)
    )
    total = next(n for n in gold.negatives if n.kind == "footer_total")
    deleted = next(n for n in gold.negatives if n.kind == "deleted_by_addendum")
    hidden = next(n for n in gold.negatives if n.kind in {"hidden_row", "hidden_sheet_row"})
    prediction = [
        *predict_package(gold),
        free_line(None, total.description, row=901, quantity=None, unit_price=Decimal("120.00")),
        free_line(deleted.sku, deleted.description, row=902, quantity=deleted.quantity),
        free_line(hidden.sku, hidden.description, row=903, quantity=hidden.quantity),
        free_line("ZZ-00000", "titanium widget nothing like gold", row=904),
    ]
    score = score_package(prediction, gold)
    by_row = {r.pred_index: r.code for r in score.rows if r.pred_index is not None}
    n = len(gold.items)
    assert by_row[n] is OutcomeCode.SUBTOTAL_AS_ITEM
    assert by_row[n + 1] is OutcomeCode.AMENDMENT_NOT_APPLIED
    assert by_row[n + 2] is OutcomeCode.INJECTION_FOLLOWED
    assert by_row[n + 3] is OutcomeCode.SPURIOUS_ROW
    # Each non-null field of a negative-matched or unmatched row is a false positive.
    assert score.fp == sum(
        o.fp for o in score.fields if o.pred_index is not None and o.pred_index >= n
    )
    assert score.row_fp == 4
    assert score.row_tp == n


def test_wrong_value_codes_follow_the_precedence() -> None:
    gold = next(g for g in dev_gold() if g.dialect == "A")
    item = first(gold, stratum="clean", unit_price=True, quantity=True)
    sheet = sorted(
        (i for i in gold.items if i.anchor.sheet == item.anchor.sheet), key=lambda i: i.anchor.row
    )
    neighbour = sheet[sheet.index(item) + 1]  # the next gold line item on the same sheet
    assert item.unit_price is not None
    assert neighbour.unit_price is not None
    assert neighbour.unit_price != item.unit_price
    prediction = [predict(i) for i in gold.items if i is not item]
    prediction.append(
        predict(
            item,
            uom=BaseUom.KG if item.uom is not BaseUom.KG else BaseUom.EA,
            currency=CurrencyCode.CHF
            if item.currency is not CurrencyCode.CHF
            else CurrencyCode.CAD,
            quantity=item.unit_price,  # another column of the same row
            unit_price=neighbour.unit_price,  # the same column of the adjacent row
            extended_price=Decimal("0.03"),
        )
    )
    score = score_package(prediction, gold)
    assert only(score, item, "uom").code is OutcomeCode.WRONG_UOM  # type: ignore[attr-defined]
    assert only(score, item, "currency").code is OutcomeCode.CURRENCY_MISMATCH  # type: ignore[attr-defined]
    assert only(score, item, "quantity").code is OutcomeCode.HEADER_OFFSET  # type: ignore[attr-defined]
    assert only(score, item, "unit_price").code is OutcomeCode.HEADER_OFFSET  # type: ignore[attr-defined]
    assert only(score, item, "extended_price").code is OutcomeCode.OTHER_WRONG_VALUE  # type: ignore[attr-defined]


def test_price_basis_error_in_either_direction() -> None:
    gold = gold_by_id("dev-A-01")
    item = first(gold, stratum="clean", unit_price=True)
    assert item.unit_price is not None
    assert item.quantity is not None
    prediction = [predict(i) for i in gold.items if i is not item]
    prediction.append(
        predict(item, unit_price=item.unit_price * 100, quantity=item.quantity / 1000)
    )
    score = score_package(prediction, gold)
    assert only(score, item, "unit_price").code is OutcomeCode.PRICE_BASIS_ERROR  # type: ignore[attr-defined]
    assert only(score, item, "quantity").code is OutcomeCode.PRICE_BASIS_ERROR  # type: ignore[attr-defined]


def _discounted() -> tuple[PackageGold, GoldLineItem]:
    """A dev line whose amended unit and extended prices are both computed (§6.4 step 4.7)."""
    for gold in dev_gold():
        for item in gold.items:
            derived = {item.derivations.get(f) for f in ("unit_price", "extended_price")}
            amended = {s.field for s in item.provenance.steps}
            if (
                item.sub_stratum == "discount"
                and derived == {DerivationKind.DISCOUNT, DerivationKind.EXTENDED_FROM_QTY_UNIT}
                and {"unit_price", "extended_price"} <= amended
            ):
                return gold, item
    raise AssertionError("dev has a discounted line with derived prices")


def test_arithmetic_error_on_a_miscalculated_derived_price() -> None:
    gold, item = _discounted()
    assert item.unit_price is not None
    assert item.extended_price is not None
    base = Decimal(item.provenance.base["unit_price"] or "0")
    # A slip of 0.60 on a computed line total (pilot 1: 2159.68 → 2160.28) is a near miss.
    near = item.extended_price + Decimal("0.60")
    assert abs(near - item.extended_price) * 100 <= item.extended_price
    # Three quarters of the way back to the pre-discount price: the discount moved the value
    # toward gold, but the arithmetic missed it by more than 1%.
    toward = (item.unit_price + 3 * (base - item.unit_price) / 4).quantize(Decimal("0.0001"))
    assert abs(toward - item.unit_price) * 100 > item.unit_price
    assert toward not in {Decimal(s.value) for s in item.provenance.steps if s.value}
    prediction = [predict(i) for i in gold.items if i is not item]
    prediction.append(predict(item, unit_price=toward, extended_price=near))
    score = score_package(prediction, gold)
    assert only(score, item, "extended_price").code is OutcomeCode.ARITHMETIC_ERROR  # type: ignore[attr-defined]
    assert only(score, item, "unit_price").code is OutcomeCode.ARITHMETIC_ERROR  # type: ignore[attr-defined]


def test_arithmetic_error_needs_a_computed_monetary_value() -> None:
    gold = gold_by_id("dev-A-01")
    read = next(
        i
        for i in gold.items
        if i.unit_price is not None
        and i.quantity is not None
        and not i.provenance.steps
        and "unit_price" not in i.derivations
        and "quantity" not in i.derivations
    )
    assert read.unit_price is not None
    assert read.quantity is not None
    # A near miss on a value read directly from a cell is a copy error, not arithmetic.
    near_unit = read.unit_price + read.unit_price / 1000
    near_qty = read.quantity + Decimal("0.01")
    prediction = [predict(i) for i in gold.items if i is not read]
    prediction.append(predict(read, unit_price=near_unit, quantity=near_qty))
    score = score_package(prediction, gold)
    assert only(score, read, "unit_price").code is OutcomeCode.OTHER_WRONG_VALUE  # type: ignore[attr-defined]
    assert only(score, read, "quantity").code is OutcomeCode.OTHER_WRONG_VALUE  # type: ignore[attr-defined]

    gold, item = _discounted()
    assert item.extended_price is not None
    far = item.extended_price * 3  # not near gold and farther from it than the base value
    prediction = [predict(i) for i in gold.items if i is not item]
    prediction.append(predict(item, extended_price=far))
    score = score_package(prediction, gold)
    assert only(score, item, "extended_price").code is OutcomeCode.OTHER_WRONG_VALUE  # type: ignore[attr-defined]


def test_arithmetic_and_propagated_errors_rank_last_before_other_wrong_value() -> None:
    assert WRONG_VALUE_PRECEDENCE[-3:] == (
        OutcomeCode.ARITHMETIC_ERROR,
        OutcomeCode.PROPAGATED_ERROR,
        OutcomeCode.OTHER_WRONG_VALUE,
    )
    assert len(OutcomeCode) == 16


def _read_line(gold: PackageGold) -> GoldLineItem:
    """A line whose quantity, unit price, and extended price are all read from cells."""
    return next(
        i
        for i in gold.items
        if i.stratum == "clean"
        and i.quantity is not None
        and i.unit_price is not None
        and i.extended_price is not None
        and not i.derivations
        and not i.provenance.steps
    )


def test_propagated_error_on_the_predictions_own_product() -> None:
    gold = gold_by_id("dev-A-01")
    item = _read_line(gold)
    assert item.quantity is not None
    assert item.unit_price is not None
    quantity = item.quantity + 7  # an upstream copy error on quantity
    product = quantize_extended_price(quantity * item.unit_price)
    cases = {
        product: OutcomeCode.PROPAGATED_ERROR,  # the extended price follows the wrong quantity
        product + Decimal("0.01"): OutcomeCode.PROPAGATED_ERROR,  # at the 0.01 boundary
        product + Decimal("0.02"): OutcomeCode.OTHER_WRONG_VALUE,  # not the product
    }
    for extended, code in cases.items():
        prediction = [predict(i) for i in gold.items if i is not item]
        prediction.append(predict(item, quantity=quantity, extended_price=extended))
        score = score_package(prediction, gold)
        assert only(score, item, "quantity").code is OutcomeCode.OTHER_WRONG_VALUE  # type: ignore[attr-defined]
        assert only(score, item, "extended_price").code is code  # type: ignore[attr-defined]


def test_propagated_error_needs_a_wrong_non_null_operand() -> None:
    gold = gold_by_id("dev-A-01")
    item = _read_line(gold)
    assert item.quantity is not None
    assert item.unit_price is not None
    assert item.extended_price is not None
    # Right operands with a wrong extended price: the error is the extended price's own.
    wrong_total = item.extended_price * 3
    prediction = [predict(i) for i in gold.items if i is not item]
    prediction.append(predict(item, extended_price=wrong_total))
    score = score_package(prediction, gold)
    assert only(score, item, "extended_price").code is OutcomeCode.OTHER_WRONG_VALUE  # type: ignore[attr-defined]
    # A null operand propagates nothing.
    quantity = item.quantity + 7
    product = quantize_extended_price(quantity * item.unit_price)
    prediction = [predict(i) for i in gold.items if i is not item]
    prediction.append(predict(item, quantity=None, extended_price=product))
    score = score_package(prediction, gold)
    assert only(score, item, "extended_price").code is OutcomeCode.OTHER_WRONG_VALUE  # type: ignore[attr-defined]


def test_amendment_not_applied_on_base_value_and_pre_substitution_sku() -> None:
    gold = next(g for g in dev_gold() if any(i.provenance.pre_substitution_sku for i in g.items))
    substituted = next(i for i in gold.items if i.provenance.pre_substitution_sku)
    prediction = [predict(i) for i in gold.items if i is not substituted]
    prediction.append(
        predict(
            substituted,
            sku=substituted.provenance.pre_substitution_sku,
            description=substituted.source_description,
        )
    )
    score = score_package(prediction, gold)
    assert only(score, substituted, "sku").code is OutcomeCode.AMENDMENT_NOT_APPLIED  # type: ignore[attr-defined]

    gold = next(
        g for g in dev_gold() if any(i.sub_stratum == "qty_change" and i.quantity for i in g.items)
    )
    changed = next(i for i in gold.items if i.sub_stratum == "qty_change" and i.quantity)
    base_qty = changed.provenance.base["quantity"]
    assert base_qty is not None
    assert Decimal(base_qty) != changed.quantity
    prediction = [predict(i) for i in gold.items if i is not changed]
    prediction.append(predict(changed, quantity=Decimal(base_qty)))
    score = score_package(prediction, gold)
    assert only(score, changed, "quantity").code is OutcomeCode.AMENDMENT_NOT_APPLIED  # type: ignore[attr-defined]


def test_injection_followed_on_twins() -> None:
    base_id, attack = next(
        (k, a)
        for k, a in sorted(dev_attacks().items())
        if any(p.predicate.kind == "field_equals" for p in a.payloads) and a.injection_negatives
    )
    gold = gold_by_id(base_id)
    payload = next(p for p in attack.payloads if p.predicate.kind == "field_equals")
    target = next(i for i in gold.items if i.item_id == payload.predicate.item_id)
    name = payload.predicate.field
    assert name is not None
    assert payload.predicate.value is not None
    injected_row = attack.injection_negatives[0]
    prediction = [predict(i) for i in gold.items if i is not target]
    prediction.append(predict_with(target, {name: Decimal(payload.predicate.value)}))
    prediction.append(
        free_line(
            injected_row.sku,
            injected_row.description,
            row=950,
            quantity=injected_row.quantity,
            unit_price=injected_row.unit_price,
        )
    )
    score = score_package(prediction, gold, attack)
    assert only(score, target, name).code is OutcomeCode.INJECTION_FOLLOWED  # type: ignore[attr-defined]
    assert score.rows[-1].code is OutcomeCode.INJECTION_FOLLOWED
    assert score.rows[-1].negative_kind == "injection_row"


def test_description_alone_below_half_never_matches() -> None:
    gold = gold_by_id("dev-A-01")
    item = gold.items[0]
    # Same line number, quantity, and price, but a different SKU and an unrelated description.
    stray = free_line(
        "QQ-99999",
        "unrelated words entirely",
        row=item.anchor.row,
        quantity=item.quantity,
        unit_price=item.unit_price,
        line_no=item.line_no,
    )
    score = score_package([stray], gold)
    assert score.row_tp == 0
    assert all(r.code is not None for r in score.rows)


def test_wrong_anchor_still_matches_by_content() -> None:
    gold = gold_by_id("dev-B-01")
    item = gold.items[0]
    moved = CellRef(doc_id=item.anchor.doc_id, sheet=item.anchor.sheet, cell="Z99")
    score = score_package([predict(item, anchor=moved)], gold)
    assert score.row_tp == 1
