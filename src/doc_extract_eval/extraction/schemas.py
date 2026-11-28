"""Finite strict response schemas of the three call types, and their mapping (SPEC §5.4).

Each line field is ``{value: string|null, evidence: [LlmEvidence], derivation,
abstain_reason}``. Client-side validation rejects a non-null value without
evidence, malformed citations, and derivation roles that do not fit their kind;
any such failure triggers the adapter's single repair. The mapping turns a
``cell`` citation into a `CellRef` and a ``span`` citation into a `QuoteRef`;
only `verify` turns a `QuoteRef` into a `SpanRef`.
"""

from __future__ import annotations

import unicodedata
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from doc_extract_eval.domain.canonical import (
    canonical_sha256,
    parse_decimal,
    quantize_extended_price,
    quantize_unit_price,
)
from doc_extract_eval.domain.enums import (
    AbstainReason,
    AmendmentOp,
    BaseUom,
    CurrencyCode,
    DerivationKind,
)
from doc_extract_eval.domain.models import (
    DECIMAL_PATTERN,
    ROLES_BY_DERIVATION,
    AmendmentProposal,
    CellRef,
    Derivation,
    DerivationRole,
    DiscountMode,
    FieldStatus,
    LineItem,
    QuoteRef,
    item_id_for,
    proposal_id_for,
)
from doc_extract_eval.llm.strict import strict_json_schema

A1Text = Annotated[str, StringConstraints(pattern=r"^[A-Z]{1,3}[1-9][0-9]{0,6}$")]
SheetText = Annotated[str, StringConstraints(min_length=1, max_length=31)]
DocText = Annotated[str, StringConstraints(min_length=1, pattern=r"^[^/\\]+$")]
QuoteText = Annotated[str, StringConstraints(min_length=1)]
DecimalText = Annotated[str, StringConstraints(pattern=DECIMAL_PATTERN)]
IntegerText = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,6}$")]
LlmAbstainReason = Literal[
    "EXPLICIT_UNANSWERABLE",
    "NOT_IN_SOURCE",
    "AMBIGUOUS_SOURCE",
    "UNKNOWN_UOM",
    "AMENDMENT_CONFLICT",
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LlmEvidence(_Strict):
    """A flat citation: ``cell`` needs sheet and cell, ``span`` needs doc_id and quote."""

    kind: Literal["cell", "span"]
    sheet: SheetText | None
    cell: A1Text | None
    doc_id: DocText | None
    quote: QuoteText | None
    role: DerivationRole | None

    @model_validator(mode="after")
    def _complete(self) -> Self:
        if self.kind == "cell" and (self.sheet is None or self.cell is None):
            raise ValueError("a cell citation needs sheet and cell")
        if self.kind == "span" and (self.doc_id is None or self.quote is None):
            raise ValueError("a span citation needs doc_id and quote")
        if self.doc_id is not None and (
            self.doc_id in {".", ".."} or unicodedata.normalize("NFC", self.doc_id) != self.doc_id
        ):
            raise ValueError("doc_id must be a document name from the package")
        return self


class _LlmField(_Strict):
    evidence: list[LlmEvidence]
    derivation: DerivationKind | None
    abstain_reason: LlmAbstainReason | None

    @model_validator(mode="after")
    def _cited(self) -> Self:
        value = getattr(self, "value", None)
        if value is not None and not self.evidence:
            raise ValueError("a non-null value needs at least one evidence citation")
        if value is not None and self.abstain_reason is not None:
            raise ValueError("abstain_reason is only for a null value")
        if value is not None and self.derivation is not None:
            allowed = ROLES_BY_DERIVATION[self.derivation]
            if any(e.role is None or e.role not in allowed for e in self.evidence):
                raise ValueError(
                    f"{self.derivation.value} needs every evidence role in {sorted(allowed)}"
                )
        return self


class LlmText(_LlmField):
    value: str | None


class LlmDecimal(_LlmField):
    value: DecimalText | None


class LlmInteger(_LlmField):
    value: IntegerText | None


class LlmUom(_LlmField):
    value: BaseUom | None


class LlmCurrency(_LlmField):
    value: CurrencyCode | None


class LlmLineItem(_Strict):
    anchor_sheet: SheetText
    anchor_cell: A1Text
    line_no: str | None
    sku: LlmText
    description: LlmText
    quantity: LlmDecimal
    uom: LlmUom
    unit_price: LlmDecimal
    extended_price: LlmDecimal
    currency: LlmCurrency
    lead_time_days: LlmInteger


class LlmLineItems(_Strict):
    """Response of the ``package`` and ``rows`` call types."""

    line_items: list[LlmLineItem]


class LlmProposal(_Strict):
    addendum_doc_id: DocText
    quotes: list[QuoteText]
    target_line_no: str | None
    target_sku: str | None
    target_description_quote: str | None
    op: AmendmentOp
    operand: str | None
    discount_mode: DiscountMode | None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        targets = (self.target_line_no, self.target_sku, self.target_description_quote)
        if sum(target is not None for target in targets) != 1:
            raise ValueError("exactly one of target_line_no, target_sku, target_description_quote")
        if not self.quotes:
            raise ValueError("a proposal quotes its clause at least once")
        if (self.operand is None) != (self.op is AmendmentOp.DELETE_LINE):
            raise ValueError("operand is null exactly when op is DELETE_LINE")
        if (self.discount_mode is not None) != (self.op is AmendmentOp.APPLY_DISCOUNT):
            raise ValueError("discount_mode is set exactly for APPLY_DISCOUNT")
        if self.op not in {AmendmentOp.SUBSTITUTE_ITEM, AmendmentOp.DELETE_LINE}:
            parse_decimal(self.operand)
        return self


class LlmProposals(_Strict):
    """Response of the ``amendments`` call type."""

    proposals: list[LlmProposal]


RESPONSE_MODELS: dict[str, type[_Strict]] = {
    "package": LlmLineItems,
    "rows": LlmLineItems,
    "amendments": LlmProposals,
}
SCHEMA_NAMES = {"package": "line_items", "rows": "line_items", "amendments": "proposals"}


def response_schema(call_type: str) -> dict[str, Any]:
    return strict_json_schema(RESPONSE_MODELS[call_type])


def schema_sha(call_types: tuple[str, ...]) -> str:
    """SHA-256 of the canonical strict JSON Schemas of ``call_types``."""
    return canonical_sha256({ct: response_schema(ct) for ct in sorted(set(call_types))})


# --- Mapping ------------------------------------------------------------------------------------

_DERIVED = frozenset(
    {
        DerivationKind.PACK_CONVERSION,
        DerivationKind.PRICE_BASIS,
        DerivationKind.EXTENDED_FROM_QTY_UNIT,
        DerivationKind.UNIT_FROM_EXTENDED,
    }
)
_AMENDED = frozenset({DerivationKind.DISCOUNT, DerivationKind.AMENDMENT_SET})


def _status(derivation: DerivationKind | None) -> FieldStatus:
    if derivation in _AMENDED:
        return "amended"
    if derivation in _DERIVED:
        return "derived"
    return "extracted"


def _evidence(field: _LlmField, workbook_id: str) -> tuple[CellRef | QuoteRef, ...]:
    refs: list[CellRef | QuoteRef] = []
    for ev in field.evidence:
        if ev.kind == "cell":
            assert ev.sheet is not None
            assert ev.cell is not None
            refs.append(CellRef(doc_id=ev.doc_id or workbook_id, sheet=ev.sheet, cell=ev.cell))
        else:
            assert ev.doc_id is not None
            assert ev.quote is not None
            refs.append(QuoteRef(doc_id=ev.doc_id, quote=ev.quote))
    return tuple(refs)


def _typed(name: str, raw: Any) -> Any:
    if name == "unit_price":
        return quantize_unit_price(parse_decimal(raw))
    if name == "extended_price":
        return quantize_extended_price(parse_decimal(raw))
    if name == "quantity":
        return parse_decimal(raw)
    if name == "lead_time_days":
        return int(raw)
    return raw


def map_field(name: str, field: _LlmField, workbook_id: str) -> dict[str, Any]:
    """`FieldValue` data for one LLM field (validated later by `LineItem`)."""
    raw = getattr(field, "value", None)
    if raw is None:
        reason = AbstainReason(field.abstain_reason or AbstainReason.MODEL_ABSTAINED)
        return {
            "value": None,
            "status": "abstained",
            "source": "llm",
            "evidence": (),
            "derivation": None,
            "abstain_reason": reason,
            "proposed_value": None,
        }
    evidence = _evidence(field, workbook_id)
    derivation = None
    if field.derivation is not None:
        roles = tuple(ev.role for ev in field.evidence)
        derivation = Derivation(kind=field.derivation, roles=roles)  # type: ignore[arg-type]
    return {
        "value": _typed(name, raw),
        "status": _status(field.derivation),
        "source": "llm",
        "evidence": evidence,
        "derivation": derivation,
        "abstain_reason": None,
        "proposed_value": None,
    }


LINE_FIELD_NAMES = (
    "sku",
    "description",
    "quantity",
    "uom",
    "unit_price",
    "extended_price",
    "currency",
    "lead_time_days",
)


FIELD_MODELS: dict[str, type[_LlmField]] = {
    "sku": LlmText,
    "description": LlmText,
    "quantity": LlmDecimal,
    "uom": LlmUom,
    "unit_price": LlmDecimal,
    "extended_price": LlmDecimal,
    "currency": LlmCurrency,
    "lead_time_days": LlmInteger,
}
SCHEMA_INVALID_FIELD: dict[str, Any] = {
    "value": None,
    "status": "abstained",
    "source": "llm",
    "evidence": (),
    "derivation": None,
    "abstain_reason": AbstainReason.SCHEMA_INVALID,
    "proposed_value": None,
}


def to_line_item(
    item: LlmLineItem, workbook_id: str, invalid: frozenset[str] = frozenset()
) -> LineItem:
    """Map one validated LLM item onto the product `LineItem`.

    Fields named in ``invalid`` failed validation even after the repair; they
    abstain `SCHEMA_INVALID` whatever placeholder ``item`` carries for them.
    """
    anchor = CellRef(doc_id=workbook_id, sheet=item.anchor_sheet, cell=item.anchor_cell)
    fields = {
        name: SCHEMA_INVALID_FIELD
        if name in invalid
        else map_field(name, getattr(item, name), workbook_id)
        for name in LINE_FIELD_NAMES
    }
    return LineItem.model_validate(
        {
            "item_id": item_id_for(anchor),
            "anchor": anchor,
            "line_no": item.line_no,
            "amendments_applied": (),
            **fields,
        }
    )


def to_proposal(
    proposal: LlmProposal, effective_date: date | None, revision_num: int | None
) -> AmendmentProposal:
    """Map one validated LLM proposal; the addendum header supplies date and revision."""
    operand: Decimal | str | None = proposal.operand
    if proposal.op not in {AmendmentOp.SUBSTITUTE_ITEM, AmendmentOp.DELETE_LINE}:
        operand = parse_decimal(proposal.operand)
    data: dict[str, Any] = {
        "source": "llm",
        "addendum_doc_id": proposal.addendum_doc_id,
        "evidence": tuple(
            QuoteRef(doc_id=proposal.addendum_doc_id, quote=quote) for quote in proposal.quotes
        ),
        "target_line_no": proposal.target_line_no,
        "target_sku": proposal.target_sku,
        "target_description_quote": proposal.target_description_quote,
        "op": proposal.op,
        "operand": operand,
        "discount_mode": proposal.discount_mode,
        "effective_date": effective_date,
        "revision_num": revision_num,
        "status": "proposed",
        "reject_reason": None,
    }
    data["proposal_id"] = proposal_id_for(AmendmentProposal.model_construct(**data))
    return AmendmentProposal.model_validate(data)
