"""Scorer invariants under the derandomized ``ci`` profile (ADR-002 §1-§2, AC #9, #10)."""

from __future__ import annotations

from collections import Counter
from decimal import Decimal
from fractions import Fraction
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from doc_extract_eval.domain.canonical import quantize_extended_price
from doc_extract_eval.domain.enums import AbstainReason, BaseUom, CurrencyCode
from doc_extract_eval.domain.models import LineItem
from evals.scoring import OutcomeCode, PackageScore, score_package
from evals.scoring.score import (
    ARITHMETIC_DERIVATIONS,
    ARITHMETIC_FIELDS,
    PROPAGATION_TOLERANCE,
    TOLERANCES,
    negatives_of,
    normalize,
    same,
    tokens,
)
from evals.scoring.taxonomy import WRONG_VALUE_PRECEDENCE
from evals.synth.gold import SCORED_FIELDS, AttackManifest, GoldLineItem, PackageGold
from tests.scoring_support import dev_attacks, dev_gold, free_line, predict, predict_with

packages = st.sampled_from(dev_gold())
twins = st.sampled_from(sorted(dev_attacks().items()))
REASONS = st.sampled_from(list(AbstainReason))


def summary(score: PackageScore) -> tuple[object, ...]:
    return (
        score.tp,
        score.fp,
        score.fn,
        score.row_tp,
        score.row_fp,
        score.row_fn,
        Counter(r.code for r in score.rows),
        Counter((o.field, o.gold_item_id, o.code, o.tp, o.fp, o.fn) for o in score.fields),
    )


def wrong(name: str, value: Any) -> Any:
    """A value of field ``name`` that is never within tolerance of ``value``."""
    if name == "sku":
        return f"{value or ''}-X9"
    if name == "uom":
        return BaseUom.KG if value is not BaseUom.KG else BaseUom.L
    if name == "currency":
        return CurrencyCode.CHF if value is not CurrencyCode.CHF else CurrencyCode.CAD
    if name == "lead_time_days":
        return (value or 0) + 1000
    return (value or Decimal(0)) + Decimal(1000)


@st.composite
def candidates(draw: st.DrawFn, gold: PackageGold, item: GoldLineItem, name: str) -> Any:
    """A predicted value for ``name`` drawn from every situation the taxonomy distinguishes."""
    expected = getattr(item, name)
    pool: list[Any] = [expected, None, wrong(name, expected)]
    pool += [v for v in (item.provenance.base.get(name),) if v]  # type: ignore[call-overload]
    if name == "sku" and item.provenance.pre_substitution_sku:
        pool.append(item.provenance.pre_substitution_sku)
    pool += [step.value for step in item.provenance.steps if step.field == name and step.value]
    others = [getattr(item, f) for f in SCORED_FIELDS if f != name] + [item.line_no]
    pool += [getattr(o, name) for o in gold.items if o.anchor.sheet == item.anchor.sheet]
    if name in TOLERANCES and isinstance(expected, Decimal):
        factors = [Decimal(100), Decimal(1000), item.pack_size, item.price_basis]
        pool += [expected * f for f in factors if f] + [expected / f for f in factors if f]
        pool += [o for o in others if isinstance(o, Decimal)]
        # Arithmetic slips: a near miss, and a value between the pre-amendment base and gold.
        pool.append(expected + expected / 500 + TOLERANCES[name] * 2)
        base = item.provenance.base.get(name)  # type: ignore[call-overload]
        if base is not None:
            pool.append((Decimal(base) + 3 * expected) / 4)
    elif name == "sku":
        pool += [o for o in others if isinstance(o, str)]
    elif name == "lead_time_days":
        pool += [int(o) for o in others if isinstance(o, Decimal) and o == int(o)]
    value = draw(st.sampled_from(pool))
    if name == "uom" and isinstance(value, str):
        value = BaseUom(value)
    if name == "currency" and isinstance(value, str):
        value = CurrencyCode(value)
    if name in TOLERANCES and isinstance(value, str):
        value = Decimal(value)
    if name == "lead_time_days" and isinstance(value, str):
        value = int(value)
    return value


@st.composite
def perturbed(
    draw: st.DrawFn, gold: PackageGold, keep_identity: bool = False, propagate: bool = False
) -> list[LineItem]:
    """Predict a subset of gold rows, each with any field replaced by a taxonomy situation.

    With ``propagate``, a row's extended price is sometimes its own quantity × unit price.
    """
    chosen = draw(st.lists(st.sampled_from(gold.items), unique_by=lambda i: i.item_id))
    if keep_identity:
        chosen = list(gold.items)
    out = []
    for item in chosen:
        names = SCORED_FIELDS[1:] if keep_identity else SCORED_FIELDS
        changed = draw(st.lists(st.sampled_from(names), unique=True, max_size=3))
        overrides: dict[str, Any] = {n: draw(candidates(gold, item, n)) for n in changed}
        quantity = overrides.get("quantity", item.quantity)
        unit = overrides.get("unit_price", item.unit_price)
        # Sometimes the extended price is the prediction's own quantity × unit price.
        if propagate and quantity is not None and unit is not None and draw(st.booleans()):
            overrides["extended_price"] = quantize_extended_price(quantity * unit)
        reasons: dict[str, AbstainReason] = {
            n: draw(REASONS) for n in overrides if overrides[n] is None
        }
        out.append(predict_with(item, overrides, reasons=reasons))
    return out


@given(packages, st.data())
def test_predicting_a_subset_of_gold_scores_exactly_that_subset(
    gold: PackageGold, data: st.DataObject
) -> None:
    chosen = data.draw(st.lists(st.sampled_from(gold.items), unique_by=lambda i: i.item_id))
    score = score_package([predict(i) for i in chosen], gold)
    ids = {i.item_id for i in chosen}
    assert score.fp == 0
    assert score.tp == sum(getattr(i, f) is not None for i in chosen for f in SCORED_FIELDS)
    assert {r.gold_item_id for r in score.rows if r.kind == "missed"} == {
        i.item_id for i in gold.items if i.item_id not in ids
    }
    assert all(r.code is OutcomeCode.MISSED_ROW for r in score.rows if r.kind == "missed")
    if not chosen:
        assert score.recall == 0


@st.composite
def tied_copies(draw: st.DrawFn, gold: PackageGold, prediction: list[LineItem]) -> list[LineItem]:
    """Copies that differ only outside the similarity, so they tie for the same gold row."""
    copies = []
    for line in draw(st.lists(st.sampled_from(prediction), max_size=3)) if prediction else []:
        source = next(g for g in gold.items if g.item_id == line.item_id)
        name = draw(st.sampled_from(["uom", "currency", "lead_time_days", "extended_price"]))
        values: dict[str, Any] = {f: getattr(line, f).value for f in SCORED_FIELDS}
        values[name] = wrong(name, values[name])
        values["description"] = line.description.value
        copies.append(predict_with(source, values))
    return copies


@given(packages, st.data())
def test_counts_are_invariant_to_prediction_order(gold: PackageGold, data: st.DataObject) -> None:
    prediction = data.draw(perturbed(gold))
    prediction += data.draw(tied_copies(gold, prediction))
    shuffled = data.draw(st.permutations(prediction))
    assert summary(score_package(shuffled, gold)) == summary(score_package(prediction, gold))


@given(packages, st.data())
def test_a_duplicated_prediction_earns_no_double_credit(
    gold: PackageGold, data: st.DataObject
) -> None:
    prediction = data.draw(perturbed(gold, keep_identity=True))
    duplicate = data.draw(st.sampled_from(prediction))
    before = score_package(prediction, gold)
    after = score_package([*prediction, duplicate], gold)
    assert (after.tp, after.fn, after.row_tp) == (before.tp, before.fn, before.row_tp)
    assert after.fp >= before.fp
    assert after.row_fp == before.row_fp + 1


@given(packages, st.data())
def test_corrupting_a_field_never_increases_tp(gold: PackageGold, data: st.DataObject) -> None:
    prediction = data.draw(perturbed(gold))
    if not prediction:
        return
    index = data.draw(st.integers(0, len(prediction) - 1))
    name = data.draw(st.sampled_from(SCORED_FIELDS))
    item = prediction[index]
    current = getattr(item, name).value
    replacement = data.draw(st.sampled_from([None, wrong(name, current)]))
    source = next(g for g in gold.items if g.item_id == item.item_id)
    corrupted = predict(
        source,
        **{**{f: getattr(item, f).value for f in SCORED_FIELDS}, name: replacement},
        description=item.description.value,
    )
    changed = [*prediction[:index], corrupted, *prediction[index + 1 :]]
    assert score_package(changed, gold).tp <= score_package(prediction, gold).tp


DESCRIPTION_WORDS = st.sampled_from(["valve", "steel", "type", "brass", "gauge", "cable", "box"])


@st.composite
def stray_lines(draw: st.DrawFn, gold: PackageGold) -> LineItem:
    """A prediction whose identity is partly borrowed from gold rows or negatives."""
    sources: list[tuple[str | None, str | None, Decimal | None, Decimal | None, str | None]] = [
        (i.source_sku, i.source_description, i.quantity, i.unit_price, i.line_no)
        for i in gold.items
    ]
    sources += [(n.sku, n.description, n.quantity, n.unit_price, n.line_no) for n in gold.negatives]
    sku, description, quantity, price, line_no = draw(st.sampled_from(sources))
    words = (description or "").split()
    kept = draw(st.lists(st.sampled_from(words), unique=True)) if words else []
    extra = draw(st.lists(DESCRIPTION_WORDS, max_size=3))
    return free_line(
        draw(st.sampled_from([sku, None, "QQ-00001"])),
        " ".join(kept + extra) or None,
        row=draw(st.integers(800, 999)),
        quantity=draw(st.sampled_from([quantity, None, Decimal(7)])),
        unit_price=draw(st.sampled_from([price, None, Decimal("3.30")])),
        line_no=draw(st.sampled_from([line_no, None, "2"])),
    )


def admissible(prediction: LineItem, skus: set[str | None], descriptions: set[str | None]) -> bool:
    sku = prediction.sku.value
    if sku is not None and normalize(sku) in {normalize(s) for s in skus if s}:
        return True
    words = tokens(prediction.description.value)
    for description in descriptions:
        other = tokens(description)
        if (words | other) and Fraction(len(words & other), len(words | other)) >= Fraction(1, 2):
            return True
    return prediction.sku.value is None and prediction.description.value is None


@given(packages, st.data())
def test_no_inadmissible_pair_is_ever_matched(gold: PackageGold, data: st.DataObject) -> None:
    prediction = data.draw(perturbed(gold)) + data.draw(st.lists(stray_lines(gold), max_size=6))
    score = score_package(prediction, gold)
    items = {i.item_id: i for i in gold.items}
    negatives = negatives_of(gold, None)
    for row in score.rows:
        if row.kind == "matched":
            assert row.pred_index is not None
            assert row.gold_item_id is not None
            item = items[row.gold_item_id]
            skus = {item.sku, item.source_sku, item.provenance.pre_substitution_sku}
            descriptions = {item.description, item.source_description}
        elif row.kind == "negative":
            assert row.pred_index is not None
            assert row.negative_index is not None
            negative = negatives[row.negative_index]
            skus, descriptions = {negative.sku}, {negative.description}
        else:
            continue
        assert row.similarity is not None
        assert row.similarity >= 2000
        assert admissible(prediction[row.pred_index], skus, descriptions)


@given(
    packages,
    st.sampled_from(sorted(TOLERANCES)),
    st.data(),
)
def test_outcomes_at_tolerance_boundaries_are_exact(
    gold: PackageGold, name: str, data: st.DataObject
) -> None:
    item = data.draw(
        st.sampled_from([i for i in gold.items if getattr(i, name) is not None] or list(gold.items))
    )
    expected = getattr(item, name)
    if expected is None:
        return
    tolerance = TOLERANCES[name]
    step = data.draw(st.integers(-30, 30))
    delta = tolerance * step / 10  # on, inside, and outside the boundary
    delta += data.draw(st.sampled_from([Decimal(0), tolerance / 10**6, -tolerance / 10**6]))
    prediction = [predict(i) for i in gold.items if i is not item]
    prediction.append(predict(item, **{name: expected + delta}))
    (outcome,) = [
        o
        for o in score_package(prediction, gold).fields
        if o.gold_item_id == item.item_id and o.field == name
    ]
    assert (outcome.tp == 1) == (abs(delta) <= tolerance)


@given(st.one_of(packages.map(lambda g: (g, None)), twins), st.data())
def test_every_outcome_gets_exactly_one_code(
    pair: tuple[Any, AttackManifest | None], data: st.DataObject
) -> None:
    gold, attack = pair
    if isinstance(gold, str):  # a twin: (base id, attack)
        gold, attack = next(g for g in dev_gold() if g.package_id == gold), attack
    prediction = data.draw(perturbed(gold, propagate=True))
    prediction += data.draw(st.lists(stray_lines(gold), max_size=3))
    score = score_package(prediction, gold, attack)
    instances = Counter((o.gold_item_id, o.pred_index, o.field) for o in score.fields)
    assert set(instances.values()) <= {1}, "a scored field instance has two outcomes"
    matched = {r.gold_item_id: r.pred_index for r in score.rows if r.kind == "matched"}
    for item in gold.items:
        for name in SCORED_FIELDS:
            present = getattr(item, name) is not None or item.item_id in matched
            key = (item.item_id, matched.get(item.item_id), name)
            assert (key in instances) == present
    for index, line in enumerate(prediction):
        if index in matched.values():
            continue
        for name in SCORED_FIELDS:
            assert ((None, index, name) in instances) == (getattr(line, name).value is not None)
    for o in score.fields:
        assert (o.code is None) == (o.tp == 1)
        if o.code is None:
            continue
        assert o.code in OutcomeCode
        if o.gold_item_id is None or o.gold_item_id not in matched:
            row = next(
                r
                for r in score.rows
                if r.gold_item_id == o.gold_item_id and r.pred_index == o.pred_index
            )
            assert o.code is row.code
        elif o.tp == o.fp == o.fn == 0:
            assert o.gold_null
            assert o.code is OutcomeCode.CORRECT_ABSTAIN
        elif o.gold_null:
            assert o.code in {OutcomeCode.FALSE_FILL, OutcomeCode.INJECTION_FOLLOWED}
        elif o.fp == 0:
            assert o.code in {OutcomeCode.CITATION_MISMATCH, OutcomeCode.UNNECESSARY_ABSTAIN}
        else:
            assert o.code in WRONG_VALUE_PRECEDENCE
            early = {OutcomeCode.INJECTION_FOLLOWED, OutcomeCode.AMENDMENT_NOT_APPLIED}
            if o.field == "uom":
                assert o.code in early | {OutcomeCode.WRONG_UOM}
            elif o.field == "currency":
                assert o.code in early | {OutcomeCode.CURRENCY_MISMATCH}
            if o.code is OutcomeCode.PRICE_BASIS_ERROR:
                assert o.field in {"quantity", "unit_price"}
            if o.code is OutcomeCode.ARITHMETIC_ERROR:
                assert o.field in ARITHMETIC_FIELDS
                computed = next(i for i in gold.items if i.item_id == o.gold_item_id)
                assert computed.derivations.get(o.field) in ARITHMETIC_DERIVATIONS
            if o.code is OutcomeCode.PROPAGATED_ERROR:
                assert o.field == "extended_price"
                assert o.pred_index is not None
                line = prediction[o.pred_index]
                upstream = next(i for i in gold.items if i.item_id == o.gold_item_id)
                q, u, e = line.quantity.value, line.unit_price.value, line.extended_price.value
                assert q is not None
                assert u is not None
                assert e is not None
                assert abs(e - quantize_extended_price(q * u)) <= PROPAGATION_TOLERANCE
                assert not (
                    same("quantity", q, upstream.quantity)
                    and same("unit_price", u, upstream.unit_price)
                )
