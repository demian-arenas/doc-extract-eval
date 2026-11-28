"""Amendment application (SPEC §5.6 step 2).

The ops are the deterministic parses plus the LLM proposals an arm admits. They
apply to the merged base items in ascending (effective_date, revision_num,
document order, sentence index), with ``None`` first. Ops of equal
(effective_date, revision_num) on one item conflict when they touch an
overlapping field, differ in (op, operand), and are not both cumulative
discounts; their overlapping fields abstain ``AMENDMENT_CONFLICT`` (every
amendable field when one of them deletes the line, which keeps the item). An
identical repeat applies once. Cumulative discounts compound, a superseding
discount replaces the earlier ones, and only an item whose quantity or unit
price changed is recomputed.

Every amended field cites what it was computed from, so `verify` can audit it:
an operand literal cites its span, a discount cites its base and each percent
clause, and a derived extended or unit price cites its sibling fields. A field
computed from any LLM input is LLM-sourced, so the verifier downgrades it
instead of treating it as a deterministic invariant.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from doc_extract_eval.domain import lexicon as nz
from doc_extract_eval.domain.canonical import (
    exact_div,
    exact_mul,
    quantize_extended_price,
    quantize_unit_price,
)
from doc_extract_eval.domain.enums import AbstainReason, AmendmentOp, DerivationKind
from doc_extract_eval.domain.models import (
    AmendmentProposal,
    Derivation,
    EvidenceRef,
    FieldValue,
    LineItem,
    QuoteRef,
    SpanRef,
)

from .deterministic import ParsedOp, resolve_target
from .deterministic.grammar import line_mentions, sku_mentions
from .verify import DocumentIndex, proposal_failure

R = AbstainReason
K = DerivationKind
Op_ = AmendmentOp
AMENDABLE = ("sku", "description", "quantity", "unit_price", "extended_price", "lead_time_days")
TOUCHED: Mapping[AmendmentOp, frozenset[str]] = {
    Op_.SET_QUANTITY: frozenset({"quantity"}),
    Op_.SET_UNIT_PRICE: frozenset({"unit_price"}),
    Op_.APPLY_DISCOUNT: frozenset({"unit_price"}),
    Op_.SET_EXTENDED_PRICE: frozenset({"extended_price", "unit_price"}),
    Op_.SUBSTITUTE_ITEM: frozenset({"sku", "description"}),
    Op_.SET_LEAD_TIME: frozenset({"lead_time_days"}),
    Op_.DELETE_LINE: frozenset(AMENDABLE),
}
_SIBLING = frozenset({K.EXTENDED_FROM_QTY_UNIT, K.UNIT_FROM_EXTENDED})
_CITABLE_BASE = frozenset({None, K.IDENTITY, K.AMENDMENT_SET})


def _key(value: date | int | None) -> tuple[int, Any]:
    return (0, 0) if value is None else (1, value)


@dataclass(frozen=True)
class Op:
    """One op to apply, with the evidence its amended fields cite."""

    proposal: AmendmentProposal
    doc_order: int
    sentence: int  # sentence index of its clause (the document's length when unresolved)
    clause: SpanRef | None  # the sentence the op consumes, when its evidence resolves to one
    expected_sku: str | None  # the SKU the clause names for its target, if any
    operand_ref: EvidenceRef | None  # cites the operand literal
    percent_ref: EvidenceRef | None  # cites the discount percent
    description: str | None  # the substitute's description
    description_ref: EvidenceRef | None

    @property
    def rank(self) -> tuple[tuple[int, Any], tuple[int, Any]]:
        return (_key(self.proposal.effective_date), _key(self.proposal.revision_num))

    @property
    def order(self) -> tuple[Any, ...]:
        return (*self.rank, self.doc_order, self.sentence)

    @property
    def llm(self) -> bool:
        return self.proposal.source == "llm"


def deterministic_op(parsed: ParsedOp, doc_order: int) -> Op:
    clause = parsed.clause
    return Op(
        proposal=parsed.proposal,
        doc_order=doc_order,
        sentence=clause.index,
        clause=clause.span,
        expected_sku=parsed.expected_sku,
        operand_ref=parsed.operand_span,
        percent_ref=clause.span,
        description=parsed.new_description,
        description_ref=parsed.new_description_span,
    )


def _substitute_description(proposal: AmendmentProposal, index: DocumentIndex) -> str | None:
    """The parenthetical right after the substitute SKU in the proposal's quote, if any."""
    operand = proposal.operand
    if not isinstance(operand, str):
        return None
    for ref in proposal.evidence:
        text = ref.quote if isinstance(ref, QuoteRef) else index.text_of(ref)
        at = text.find(operand)
        if at < 0:
            continue
        rest = text[at + len(operand) :].lstrip()
        if rest.startswith("(") and ")" in rest:
            inner = " ".join(rest[1 : rest.index(")")].split())
            return inner or None
    return None


def llm_op(proposal: AmendmentProposal, index: DocumentIndex) -> Op:
    """An LLM proposal as an op; its clause is the sentence its first quote resolves into."""
    doc = index.texts.get(proposal.addendum_doc_id)
    first = proposal.evidence[0]
    span = index.resolve_quote(first.doc_id, first.quote) if isinstance(first, QuoteRef) else first
    clause = index.clause_of(span) if span is not None else None
    sentence = len(doc.sentences) if doc is not None else 0
    if clause is not None and doc is not None:
        sentence = doc.sentences.index(clause)
    return Op(
        proposal=proposal,
        doc_order=index.text_order.get(proposal.addendum_doc_id, len(index.texts)),
        sentence=sentence,
        clause=clause,
        expected_sku=None,
        operand_ref=first,
        percent_ref=first,
        description=_substitute_description(proposal, index),
        description_ref=first,
    )


# --- Field values ---------------------------------------------------------------------------------


def _claim(
    value: Any,
    evidence: Sequence[EvidenceRef],
    kind: DerivationKind,
    roles: Sequence[str],
    llm: bool,
) -> dict[str, Any]:
    status = "derived" if kind in _SIBLING else "amended"
    return {
        "value": value,
        "status": status,
        "source": "llm" if llm else "deterministic",
        "evidence": tuple(evidence),
        "derivation": Derivation(kind=kind, roles=tuple(roles)),  # type: ignore[arg-type]
        "abstain_reason": None,
        "proposed_value": None,
    }


def _abstain(reason: AbstainReason, llm: bool = False) -> dict[str, Any]:
    return {
        "value": None,
        "status": "abstained",
        "source": "llm" if llm else "deterministic",
        "evidence": (),
        "derivation": None,
        "abstain_reason": reason,
        "proposed_value": None,
    }


def _data(value: FieldValue[Any]) -> dict[str, Any]:
    return {
        "value": value.value,
        "status": value.status,
        "source": value.source,
        "evidence": value.evidence,
        "derivation": value.derivation,
        "abstain_reason": value.abstain_reason,
        "proposed_value": value.proposed_value,
    }


def _kind(data: Mapping[str, Any]) -> DerivationKind | None:
    derivation = data["derivation"]
    return None if derivation is None else derivation.kind


def _is_llm(data: Mapping[str, Any]) -> bool:
    return bool(data["source"] == "llm")


@dataclass(frozen=True)
class _Step:
    percent: Decimal
    superseding: bool
    ref: EvidenceRef
    order: tuple[int, int]  # (document order, offset) as the verifier orders steps
    llm: bool


@dataclass
class _State:
    fields: dict[str, dict[str, Any]]
    base_extended: dict[str, Any]
    discount_base: dict[str, Any]
    steps: list[_Step] = field(default_factory=list)
    dirty: bool = False
    deleted: bool = False
    applied: list[str] = field(default_factory=list)


def _first_ref(data: Mapping[str, Any]) -> EvidenceRef:
    return data["evidence"][0]  # type: ignore[no-any-return]


def _unit_from_extended(state: _State, llm: bool) -> dict[str, Any]:
    ext, qty = state.fields["extended_price"], state.fields["quantity"]
    if qty["value"] is None:
        return _abstain(qty["abstain_reason"], llm)
    if qty["value"] == 0 or _kind(qty) in _SIBLING:
        return _abstain(R.AMBIGUOUS_SOURCE, llm)
    return _claim(
        quantize_unit_price(exact_div(ext["value"], qty["value"])),
        (_first_ref(ext), _first_ref(qty)),
        K.UNIT_FROM_EXTENDED,
        ("extended_price", "quantity"),
        llm or _is_llm(qty),
    )


def _discounted(state: _State) -> dict[str, Any]:
    base = state.discount_base
    llm = _is_llm(base) or any(step.llm for step in state.steps)
    if base["value"] is None:
        return _abstain(base["abstain_reason"], llm)
    if _kind(base) not in _CITABLE_BASE or len(base["evidence"]) != 1:
        return _abstain(R.AMBIGUOUS_SOURCE, llm)
    factor = Decimal(1)
    for step in state.steps:  # effective order: a superseding step already reset the list
        factor = exact_mul(factor, 1 - exact_div(step.percent, Decimal(100)))
    value = quantize_unit_price(exact_mul(base["value"], factor))
    audit = Decimal(1)  # the verifier recomputes the cited steps in document order
    for step in sorted(state.steps, key=lambda s: s.order):
        rate = 1 - exact_div(step.percent, Decimal(100))
        audit = rate if step.superseding else exact_mul(audit, rate)
    if quantize_unit_price(exact_mul(base["value"], audit)) != value:
        return _abstain(R.AMBIGUOUS_SOURCE, llm)
    return _claim(
        value,
        (_first_ref(base), *(step.ref for step in state.steps)),
        K.DISCOUNT,
        ("base", *("percent" for _ in state.steps)),
        llm,
    )


def _step_order(op: Op, index: DocumentIndex) -> tuple[int, int]:
    ref = op.percent_ref
    if isinstance(ref, SpanRef):
        return (op.doc_order, ref.start)
    if isinstance(ref, QuoteRef):
        span = index.resolve_quote(ref.doc_id, ref.quote)
        if span is not None:
            return (op.doc_order, span.start)
    return (op.doc_order, op.clause.start if op.clause is not None else 0)


def _apply(op: Op, state: _State, index: DocumentIndex) -> None:
    p = op.proposal
    llm = op.llm
    fields = state.fields
    if p.op is Op_.DELETE_LINE:
        state.deleted = True
        return
    assert p.operand is not None
    if p.op is Op_.SUBSTITUTE_ITEM:
        assert isinstance(p.operand, str)
        assert op.operand_ref is not None
        fields["sku"] = _claim(p.operand, (op.operand_ref,), K.AMENDMENT_SET, ("span",), llm)
        if op.description is not None and op.description_ref is not None:
            fields["description"] = _claim(
                op.description, (op.description_ref,), K.AMENDMENT_SET, ("span",), llm
            )
        else:
            fields["description"] = _abstain(R.NOT_IN_SOURCE, llm)
        return
    assert isinstance(p.operand, Decimal)
    if p.op is Op_.APPLY_DISCOUNT:
        assert op.percent_ref is not None
        step = _Step(
            percent=p.operand,
            superseding=p.discount_mode == "superseding",
            ref=op.percent_ref,
            order=_step_order(op, index),
            llm=llm,
        )
        state.steps = [step] if step.superseding else [*state.steps, step]
        fields["unit_price"] = _discounted(state)
        state.dirty = True
        return
    assert op.operand_ref is not None
    if p.op is Op_.SET_QUANTITY:
        fields["quantity"] = _claim(p.operand, (op.operand_ref,), K.AMENDMENT_SET, ("span",), llm)
        state.dirty = True
    elif p.op is Op_.SET_UNIT_PRICE:
        fields["unit_price"] = _claim(
            quantize_unit_price(p.operand), (op.operand_ref,), K.AMENDMENT_SET, ("span",), llm
        )
        state.discount_base, state.steps = fields["unit_price"], []
        state.dirty = True
    elif p.op is Op_.SET_EXTENDED_PRICE:
        fields["extended_price"] = _claim(
            quantize_extended_price(p.operand), (op.operand_ref,), K.AMENDMENT_SET, ("span",), llm
        )
        fields["unit_price"] = _unit_from_extended(state, llm)
        state.discount_base, state.steps = fields["unit_price"], []
        state.dirty = False
    elif p.op is Op_.SET_LEAD_TIME:
        if p.operand != p.operand.to_integral_value() or p.operand < 0:
            fields["lead_time_days"] = _abstain(R.PARSE_FAILED, llm)
        else:
            fields["lead_time_days"] = _claim(
                int(p.operand), (op.operand_ref,), K.AMENDMENT_SET, ("span",), llm
            )


def _recompute(state: _State) -> None:
    """Extended = quantity × unit price, for an item an op other than SET_EXTENDED_PRICE changed."""
    qty, unit = state.fields["quantity"], state.fields["unit_price"]
    if state.fields["extended_price"]["abstain_reason"] is R.AMENDMENT_CONFLICT:
        return
    base_reason = state.base_extended["abstain_reason"]
    if base_reason in (R.FORMULA_UNCACHED, R.ARITHMETIC_MISMATCH):
        state.fields["extended_price"] = state.base_extended
        return
    llm = _is_llm(qty) or _is_llm(unit)
    for operand in (qty, unit):
        if operand["value"] is None:
            state.fields["extended_price"] = _abstain(operand["abstain_reason"], llm)
            return
    if _kind(qty) in _SIBLING or _kind(unit) in _SIBLING:
        state.fields["extended_price"] = _abstain(R.AMBIGUOUS_SOURCE, llm)
        return
    state.fields["extended_price"] = _claim(
        quantize_extended_price(exact_mul(qty["value"], unit["value"])),
        (_first_ref(qty), _first_ref(unit)),
        K.EXTENDED_FROM_QTY_UNIT,
        ("quantity", "unit_price"),
        llm,
    )


def _same(a: Op, b: Op) -> bool:
    pa, pb = a.proposal, b.proposal
    return (pa.op, pa.operand, pa.discount_mode) == (pb.op, pb.operand, pb.discount_mode)


def _conflict(a: Op, b: Op) -> frozenset[str]:
    """The fields two equal-rank ops on one item conflict on (empty: no conflict)."""
    if _same(a, b):
        return frozenset()
    pa, pb = a.proposal, b.proposal
    if (
        pa.op is Op_.APPLY_DISCOUNT
        and pb.op is Op_.APPLY_DISCOUNT
        and pa.discount_mode == pb.discount_mode == "cumulative"
    ):
        return frozenset()
    overlap = TOUCHED[pa.op] & TOUCHED[pb.op]
    if not overlap:
        return frozenset()
    if Op_.DELETE_LINE in (pa.op, pb.op):
        return frozenset(AMENDABLE)
    return overlap


@dataclass(frozen=True)
class Applied:
    items: tuple[LineItem, ...]  # surviving items, in input order
    proposals: tuple[AmendmentProposal, ...]  # every op's proposal with its final status
    consumed: frozenset[SpanRef]  # clauses of applied ops
    targets: Mapping[str, str]  # proposal_id -> item_id of every resolved op


def _target(op: Op, items: Sequence[LineItem]) -> tuple[LineItem | None, str | None]:
    p = op.proposal
    item = resolve_target(
        items,
        line_no=p.target_line_no,
        sku=p.target_sku,
        description=p.target_description_quote,
    )
    if item is None:
        return None, "target_not_unique"
    if op.expected_sku is not None and (
        item.sku.value is None or nz.norm(item.sku.value) != nz.norm(op.expected_sku)
    ):
        return None, "target_sku_mismatch"
    return item, None


def apply_ops(items: Sequence[LineItem], ops: Sequence[Op], index: DocumentIndex) -> Applied:
    """Apply ``ops`` to the base ``items`` (SPEC §5.6 step 2)."""
    status: dict[str, tuple[str, str | None]] = {}
    by_item: dict[str, list[Op]] = {}
    targets: dict[str, str] = {}
    for op in ops:
        item, reason = _target(op, items)
        if item is None:
            status[op.proposal.proposal_id] = ("rejected", reason)
            continue
        targets[op.proposal.proposal_id] = item.item_id
        by_item.setdefault(item.item_id, []).append(op)
    consumed: set[SpanRef] = set()
    out: list[LineItem] = []
    for item in items:
        item_ops = sorted(by_item.get(item.item_id, []), key=lambda o: o.order)
        if not item_ops:
            out.append(item)
            continue
        fields = {name: _data(getattr(item, name)) for name in AMENDABLE}
        state = _State(
            fields=fields,
            base_extended=fields["extended_price"],
            discount_base=fields["unit_price"],
        )
        position = 0
        while position < len(item_ops):
            group = [o for o in item_ops[position:] if o.rank == item_ops[position].rank]
            position += len(group)
            kept: list[Op] = []
            for op in group:
                if any(_same(op, other) for other in kept):
                    status[op.proposal.proposal_id] = ("applied", None)  # an identical repeat
                    if op.clause is not None:
                        consumed.add(op.clause)
                else:
                    kept.append(op)
            conflicted: set[str] = set()
            in_conflict: set[str] = set()
            for i, a in enumerate(kept):
                for b in kept[i + 1 :]:
                    overlap = _conflict(a, b)
                    if overlap:
                        conflicted |= overlap
                        in_conflict |= {a.proposal.proposal_id, b.proposal.proposal_id}
            for op in kept:
                pid = op.proposal.proposal_id
                status[pid] = ("applied", None)
                if op.clause is not None:
                    consumed.add(op.clause)
                state.applied.append(pid)
                if pid not in in_conflict:
                    _apply(op, state, index)
            if conflicted:
                llm = any(op.llm for op in kept if op.proposal.proposal_id in in_conflict)
                for name in conflicted:
                    state.fields[name] = _abstain(R.AMENDMENT_CONFLICT, llm)
                if "unit_price" in conflicted:
                    state.discount_base, state.steps = state.fields["unit_price"], []
                if conflicted & {"quantity", "unit_price"}:
                    state.dirty = True  # the extended price takes the conflict of its operand
        if state.deleted:
            continue
        if state.dirty:
            _recompute(state)
        out.append(
            LineItem.model_validate(
                {
                    **item.model_dump(),
                    **state.fields,
                    "amendments_applied": tuple(state.applied),
                }
            )
        )
    proposals = []
    for op in ops:
        final, reason = status.get(op.proposal.proposal_id, ("proposed", None))
        proposals.append(op.proposal.model_copy(update={"status": final, "reject_reason": reason}))
    return Applied(
        items=tuple(out),
        proposals=tuple(proposals),
        consumed=frozenset(consumed),
        targets=targets,
    )


def amend(
    items: Sequence[LineItem],
    deterministic: Sequence[Op],
    proposals: Sequence[AmendmentProposal],
    index: DocumentIndex,
    *,
    requested: Sequence[SpanRef],
    verified: bool,
) -> Applied:
    """Apply the deterministic ops and the LLM ``proposals`` an arm admits to ``items``.

    `hybrid` admits every proposal, and an applied one whose quote resolves to
    no sentence consumes the requested clauses that name its target.
    `hybrid_verified` first runs the §5.7 proposal checks against the
    ``requested`` clauses and admits only those that pass; a failed proposal is
    `rejected` and never applied. The result lists every proposal,
    deterministic first, with its final status.
    """
    rejected: dict[str, AmendmentProposal] = {}
    admitted: list[Op] = []
    for proposal in proposals:
        reason = proposal_failure(proposal, index, items, requested) if verified else None
        if reason is None:
            admitted.append(llm_op(proposal, index))
        else:
            rejected[proposal.proposal_id] = proposal.model_copy(
                update={"status": "rejected", "reject_reason": reason}
            )
    applied = apply_ops(items, (*deterministic, *admitted), index)
    statuses = {p.proposal_id: p for p in applied.proposals} | rejected
    every = (*(op.proposal for op in deterministic), *proposals)
    consumed = applied.consumed
    if not verified:
        consumed |= _answered(admitted, applied, items, requested, index)
    return Applied(
        items=applied.items,
        proposals=tuple(statuses[p.proposal_id] for p in every),
        consumed=consumed,
        targets=applied.targets,
    )


def _answered(
    ops: Sequence[Op],
    applied: Applied,
    items: Sequence[LineItem],
    requested: Sequence[SpanRef],
    index: DocumentIndex,
) -> frozenset[SpanRef]:
    """The requested clauses that applied, unverified LLM ops answer without a resolved quote.

    `hybrid` leaves quotes unresolved (SPEC §5.1), so an applied op whose quote
    matches no sentence consumes every requested clause of its addendum that
    names its target. Otherwise the clause would stay unconsumed and abstain
    the very line the op just amended.
    """
    by_id = {item.item_id: item for item in items}
    skus = _skus(items)
    status = {p.proposal_id: p.status for p in applied.proposals}
    out: set[SpanRef] = set()
    for op in ops:
        pid = op.proposal.proposal_id
        if op.clause is not None or status.get(pid) != "applied" or pid not in applied.targets:
            continue
        target = by_id[applied.targets[pid]]
        for span in requested:
            if span.doc_id != op.proposal.addendum_doc_id:
                continue
            text = index.texts[span.doc_id].text[span.start : span.end]
            if target.item_id in _named(text, items, skus):
                out.add(span)
    return frozenset(out)


def _skus(items: Sequence[LineItem]) -> list[str]:
    return sorted({i.sku.value for i in items if i.sku.value is not None})


def _named(text: str, items: Sequence[LineItem], skus: Sequence[str]) -> set[str]:
    """The ids of the ``items`` a clause names, by line number or by base SKU (SPEC §5.2)."""
    lines = {nz.norm(line) for line in line_mentions(text)}
    named = {nz.norm(sku) for sku in sku_mentions(text, skus)}
    return {
        item.item_id
        for item in items
        if (item.line_no is not None and nz.norm(item.line_no) in lines)
        or (item.sku.value is not None and nz.norm(item.sku.value) in named)
    }


def mark_unconsumed(
    items: Sequence[LineItem],
    base: Sequence[LineItem],
    clauses: Sequence[tuple[str, AbstainReason]],
) -> tuple[LineItem, ...]:
    """Abstain the amendable fields of every line an unconsumed commercial clause names.

    ``clauses`` pairs each unconsumed clause's text with its reason:
    ``UNPARSED_AMENDMENT``, or the outcome of the tier 3 unit that carried it
    (``BUDGET_EXCEEDED``, ``PROVIDER_ERROR``, ``OUTPUT_TRUNCATED``). A clause names
    a line by its line number or by a base SKU (SPEC §5.2).
    """
    skus = _skus(base)
    reasons: dict[str, AbstainReason] = {}
    for text, reason in clauses:
        for item_id in sorted(_named(text, base, skus)):
            reasons.setdefault(item_id, reason)
    if not reasons:
        return tuple(items)
    out = []
    for item in items:
        mark = reasons.get(item.item_id)
        if mark is None:
            out.append(item)
            continue
        update = {name: _abstain(mark) for name in AMENDABLE}
        out.append(LineItem.model_validate({**item.model_dump(), **update}))
    return tuple(out)
