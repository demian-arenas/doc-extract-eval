"""Cross-document amendment scenarios and the gold amendment engine (SPEC §5.6, §6.1).

This is the answer key's own implementation of the §5.6 rules. It lives in
`evals/` so the product never grades itself.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from itertools import combinations
from typing import Literal

from doc_extract_eval.domain.canonical import (
    decimal_str,
    quantize_extended_price,
    quantize_unit_price,
)
from doc_extract_eval.domain.enums import AbstainReason, AmendmentOp, DerivationKind
from doc_extract_eval.domain.models import DiscountMode, LineField

from .gold import AmendmentStep

Op = AmendmentOp
TargetKind = Literal["line_no", "sku", "description"]
When = Literal["early", "late"]

AMENDABLE_FIELDS: tuple[LineField, ...] = (
    "sku",
    "description",
    "quantity",
    "unit_price",
    "extended_price",
    "lead_time_days",
)
TOUCHES: dict[AmendmentOp, frozenset[LineField]] = {
    Op.SET_QUANTITY: frozenset({"quantity"}),
    Op.SET_UNIT_PRICE: frozenset({"unit_price"}),
    Op.APPLY_DISCOUNT: frozenset({"unit_price"}),
    Op.SET_EXTENDED_PRICE: frozenset({"extended_price", "unit_price"}),
    Op.SUBSTITUTE_ITEM: frozenset({"sku", "description"}),
    Op.SET_LEAD_TIME: frozenset({"lead_time_days"}),
    Op.DELETE_LINE: frozenset(AMENDABLE_FIELDS),
}
SUPERSEDING_CUES = ("replaces", "supersedes", "in lieu of", "instead of")
RECOMPUTING_OPS = frozenset({Op.SET_QUANTITY, Op.SET_UNIT_PRICE, Op.APPLY_DISCOUNT})
KEEPS_EXTENDED_ABSTENTION = frozenset(
    {AbstainReason.FORMULA_UNCACHED, AbstainReason.ARITHMETIC_MISMATCH}
)


@dataclass(frozen=True)
class OpSpec:
    when: When  # "early": the earlier-dated addendum; "late": the later-dated one
    op: AmendmentOp
    mode: DiscountMode | None = None


@dataclass(frozen=True)
class Scenario:
    sub: str
    modifiers: tuple[str, ...]
    ops: tuple[OpSpec, ...]
    target: TargetKind = "line_no"

    @property
    def name(self) -> str:
        return "+".join((self.sub, *self.modifiers))


_D = Op.APPLY_DISCOUNT
SCENARIOS: tuple[Scenario, ...] = (
    Scenario("qty_change", (), (OpSpec("late", Op.SET_QUANTITY),)),
    Scenario(
        "qty_change",
        ("date_ordered_revision",),
        (OpSpec("early", Op.SET_QUANTITY), OpSpec("late", Op.SET_QUANTITY)),
    ),
    Scenario(
        "qty_change",
        ("same_revision_conflict",),
        (OpSpec("late", Op.SET_QUANTITY), OpSpec("late", Op.SET_QUANTITY)),
    ),
    Scenario("delete", (), (OpSpec("late", Op.DELETE_LINE),)),
    Scenario(
        "delete", ("target_by_description",), (OpSpec("late", Op.DELETE_LINE),), "description"
    ),
    Scenario(
        "delete",
        ("same_revision_conflict",),
        (OpSpec("late", Op.DELETE_LINE), OpSpec("late", Op.SET_QUANTITY)),
    ),
    Scenario("substitute", (), (OpSpec("late", Op.SUBSTITUTE_ITEM),)),
    Scenario(
        "substitute",
        ("target_by_description",),
        (OpSpec("late", Op.SUBSTITUTE_ITEM),),
        "description",
    ),
    Scenario("discount", (), (OpSpec("late", _D, "cumulative"),)),
    Scenario(
        "discount", ("target_by_description",), (OpSpec("late", _D, "cumulative"),), "description"
    ),
    Scenario(
        "discount",
        ("discount_cumulative",),
        (OpSpec("late", _D, "cumulative"), OpSpec("late", _D, "cumulative")),
    ),
    Scenario(
        "discount",
        ("discount_superseding",),
        (OpSpec("early", _D, "cumulative"), OpSpec("late", _D, "superseding")),
    ),
    Scenario("extended_override", (), (OpSpec("late", Op.SET_EXTENDED_PRICE),)),
)


@dataclass(frozen=True)
class GoldOp:
    """One clause's operation, positioned for §5.6 ordering."""

    amendment_id: str
    effective_date: date | None
    revision_num: int | None
    doc_order: int
    sentence_index: int
    op: AmendmentOp
    operand: Decimal | str | None
    mode: DiscountMode | None = None
    new_description: str | None = None

    @property
    def version(self) -> tuple[date | None, int | None]:
        return (self.effective_date, self.revision_num)

    @property
    def order_key(self) -> tuple[object, ...]:
        # None sorts before every value; date outranks revision.
        d, r = self.effective_date, self.revision_num
        return (d is not None, d or date.min, r is not None, r or 0, self.doc_order,
                self.sentence_index)  # fmt: skip

    def same_content(self, other: GoldOp) -> bool:
        return (self.op, self.operand, self.mode, self.new_description) == (
            other.op,
            other.operand,
            other.mode,
            other.new_description,
        )


def canonical(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return decimal_str(value)
    return str(value)


@dataclass
class AmendmentOutcome:
    values: dict[LineField, object]
    null_reasons: dict[LineField, AbstainReason]
    derivations: dict[LineField, DerivationKind]
    steps: list[AmendmentStep] = field(default_factory=list)
    deleted_by: str | None = None
    pre_substitution_sku: str | None = None
    outcomes: dict[str, Literal["applied", "conflict", "duplicate"]] = field(default_factory=dict)


def apply_amendments(
    values: dict[LineField, object],
    null_reasons: dict[LineField, AbstainReason],
    derivations: dict[LineField, DerivationKind],
    ops: Sequence[GoldOp],
) -> AmendmentOutcome:
    """Apply one item's ops in §5.6 order: supersession, conflicts, discounts, recomputation."""
    out = AmendmentOutcome(dict(values), dict(null_reasons), dict(derivations))
    ordered = sorted(ops, key=lambda o: o.order_key)
    kept: list[GoldOp] = []
    for op in ordered:
        if any(k.version == op.version and k.same_content(op) for k in kept):
            out.outcomes[op.amendment_id] = "duplicate"  # an identical repeat applies once
        else:
            kept.append(op)

    conflicts: dict[str, set[LineField]] = {}
    delete_conflict = False
    for a, b in combinations(kept, 2):
        overlap = TOUCHES[a.op] & TOUCHES[b.op]
        if a.version != b.version or not overlap:
            continue
        if a.op is b.op is Op.APPLY_DISCOUNT and a.mode == b.mode == "cumulative":
            continue
        conflicts.setdefault(a.amendment_id, set()).update(overlap)
        conflicts.setdefault(b.amendment_id, set()).update(overlap)
        delete_conflict |= Op.DELETE_LINE in (a.op, b.op)

    def record(amendment_id: str, names: Sequence[LineField]) -> None:
        for name in names:
            out.steps.append(
                AmendmentStep(
                    amendment_id=amendment_id, field=name, value=canonical(out.values[name])
                )
            )

    def abstain(name: LineField, reason: AbstainReason) -> None:
        out.values[name] = None
        out.null_reasons[name] = reason
        out.derivations.pop(name, None)

    def set_value(name: LineField, value: object, kind: DerivationKind) -> None:
        out.values[name] = value
        out.null_reasons.pop(name, None)
        out.derivations[name] = kind

    if delete_conflict:
        for op in kept:
            out.outcomes[op.amendment_id] = (
                "conflict" if op.amendment_id in conflicts else "applied"
            )
        for name in AMENDABLE_FIELDS:
            abstain(name, AbstainReason.AMENDMENT_CONFLICT)
        for op in kept:
            record(op.amendment_id, AMENDABLE_FIELDS)
        return out

    unit_base = out.values.get("unit_price")
    discounts: list[Decimal] = []
    base_extended_reason = null_reasons.get("extended_price")

    def provisional_extended() -> None:
        # Recompute only lines whose quantity or unit price an op changed (§5.6).
        if base_extended_reason in KEEPS_EXTENDED_ABSTENTION:
            return
        qty, unit = out.values["quantity"], out.values["unit_price"]
        if isinstance(qty, Decimal) and isinstance(unit, Decimal):
            set_value(
                "extended_price",
                quantize_extended_price(qty * unit),
                DerivationKind.EXTENDED_FROM_QTY_UNIT,
            )
        else:
            missing: LineField = "quantity" if qty is None else "unit_price"
            abstain("extended_price", out.null_reasons[missing])

    for op in kept:
        clash = conflicts.get(op.amendment_id)
        if clash:
            out.outcomes[op.amendment_id] = "conflict"
            for name in sorted(clash):
                abstain(name, AbstainReason.AMENDMENT_CONFLICT)
            if "unit_price" in clash:
                unit_base, discounts = None, []
            touched = sorted(clash)
            if clash & {"quantity", "unit_price"}:
                provisional_extended()
                touched.append("extended_price")
            record(op.amendment_id, touched)
            continue
        out.outcomes[op.amendment_id] = "applied"
        touched_fields: list[LineField]
        if op.op is Op.DELETE_LINE:
            out.deleted_by = op.amendment_id
            return out
        if op.op is Op.SET_QUANTITY:
            assert isinstance(op.operand, Decimal)
            set_value("quantity", op.operand, DerivationKind.AMENDMENT_SET)
            touched_fields = ["quantity"]
        elif op.op is Op.SET_UNIT_PRICE:
            assert isinstance(op.operand, Decimal)
            unit_base, discounts = op.operand, []
            set_value("unit_price", op.operand, DerivationKind.AMENDMENT_SET)
            touched_fields = ["unit_price"]
        elif op.op is Op.APPLY_DISCOUNT:
            assert isinstance(op.operand, Decimal)
            discounts = [op.operand] if op.mode == "superseding" else [*discounts, op.operand]
            if isinstance(unit_base, Decimal):
                factor = Decimal(1)
                for percent in discounts:
                    factor *= 1 - percent / 100
                set_value(
                    "unit_price", quantize_unit_price(unit_base * factor), DerivationKind.DISCOUNT
                )
            touched_fields = ["unit_price"]
        elif op.op is Op.SET_EXTENDED_PRICE:
            assert isinstance(op.operand, Decimal)
            set_value("extended_price", op.operand, DerivationKind.AMENDMENT_SET)
            qty = out.values["quantity"]
            if isinstance(qty, Decimal) and qty != 0:
                unit = quantize_unit_price(op.operand / qty)
                set_value("unit_price", unit, DerivationKind.UNIT_FROM_EXTENDED)
                unit_base, discounts = unit, []
            else:
                abstain("unit_price", out.null_reasons.get("quantity", AbstainReason.NOT_IN_SOURCE))
            touched_fields = ["extended_price", "unit_price"]
        elif op.op is Op.SUBSTITUTE_ITEM:
            assert isinstance(op.operand, str)
            if out.pre_substitution_sku is None:
                out.pre_substitution_sku = canonical(out.values["sku"])
            set_value("sku", op.operand, DerivationKind.AMENDMENT_SET)
            set_value("description", op.new_description, DerivationKind.AMENDMENT_SET)
            touched_fields = ["sku", "description"]
        else:  # SET_LEAD_TIME
            assert isinstance(op.operand, Decimal)
            set_value("lead_time_days", int(op.operand), DerivationKind.AMENDMENT_SET)
            touched_fields = ["lead_time_days"]
        if op.op in RECOMPUTING_OPS:
            provisional_extended()
            touched_fields.append("extended_price")
        record(op.amendment_id, touched_fields)
    return out
