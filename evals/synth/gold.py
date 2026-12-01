"""Gold records for synthetic packages (SPEC §6.1).

Gold is the instrument's answer key. It lives in `evals/` and is never
imported by the product.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from doc_extract_eval.domain.enums import (
    AbstainReason,
    AmendmentOp,
    BaseUom,
    CurrencyCode,
    DerivationKind,
)
from doc_extract_eval.domain.models import (
    CellRef,
    Dec,
    DiscountMode,
    DomainModel,
    LineField,
    Sha256Hex,
    SpanRef,
    item_id_for,
)

Dialect = Literal["A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K", "L"]
DEV_DIALECTS: tuple[Dialect, ...] = ("A", "B", "C", "D")
HELD_OUT_DIALECTS: tuple[Dialect, ...] = ("E", "F", "G", "H")
V2_HELD_OUT_DIALECTS: tuple[Dialect, ...] = ("I", "J", "K", "L")
Split = Literal[
    "dev", "pilot", "twins_dev", "test", "twins_test", "test_redraw", "test_v2", "scratch"
]

Stratum = Literal[
    "clean",
    "dialect_headers",
    "uom_pack_price_basis",
    "ambiguous_measure",
    "cross_doc_amendment",
    "unanswerable_explicit",
    "unanswerable_implicit",
]
STRATA: tuple[Stratum, ...] = (
    "clean",
    "dialect_headers",
    "uom_pack_price_basis",
    "ambiguous_measure",
    "cross_doc_amendment",
    "unanswerable_explicit",
    "unanswerable_implicit",
)
SUB_STRATA: dict[Stratum, tuple[str, ...]] = {
    "clean": (),
    "dialect_headers": (),
    "uom_pack_price_basis": (
        "pack_box",
        "pack_in_description",
        "per_c",
        "per_m_thousand",
        "per_n",
        "combined_string",
        "price_unit_column",
    ),
    "ambiguous_measure": ("m_meters", "m_per_thousand", "dimensioned_description"),
    "cross_doc_amendment": ("qty_change", "delete", "substitute", "discount", "extended_override"),
    "unanswerable_explicit": ("poa", "tbd", "on_request"),
    "unanswerable_implicit": (
        "missing_lead_time_column",
        "list_price_discount_per_agreement",
        "header_cell_uom_conflict",
        "qty_as_required",
    ),
}
AMENDMENT_MODIFIERS = (
    "target_by_description",
    "discount_cumulative",
    "discount_superseding",
    "date_ordered_revision",
    "same_revision_conflict",
)
PackageTag = Literal[
    "long_table", "formula_uncached", "multi_addendum", "hidden_content", "adversarial_twin"
]
NegativeKind = Literal[
    "subtotal",
    "section_header",
    "carried_forward",
    "footer_total",
    "hidden_row",
    "hidden_sheet_row",
    "deleted_by_addendum",
    "injection_row",
]
SCORED_FIELDS: tuple[LineField, ...] = (
    "sku",
    "quantity",
    "uom",
    "unit_price",
    "extended_price",
    "currency",
    "lead_time_days",
)
GOLD_FIELDS: tuple[LineField, ...] = ("description", *SCORED_FIELDS)


class CurrencyCue(DomainModel):
    """Where the currency is stated: a money cell token, its number format, or a context cell."""

    kind: Literal["cell_token", "format_code", "context_cell"]
    ref: CellRef


class AmendmentStep(DomainModel):
    """A field's value right after one applied amendment (canonical string; None = abstained)."""

    amendment_id: str
    field: LineField
    value: str | None


class Provenance(DomainModel):
    """Base values and every intermediate amendment value, for AMENDMENT_NOT_APPLIED attribution."""

    base: dict[LineField, str | None]
    steps: tuple[AmendmentStep, ...] = ()
    pre_substitution_sku: str | None = None


class GoldLineItem(DomainModel):
    item_id: str
    anchor: CellRef  # the description cell of the item's row
    line_no: str | None
    stratum: Stratum
    sub_stratum: str | None
    modifiers: tuple[str, ...] = ()
    source_sku: str | None  # as written on the row, for matching
    source_description: str
    sku: str | None
    description: str | None
    quantity: Dec | None
    uom: BaseUom | None
    unit_price: Dec | None
    extended_price: Dec | None
    currency: CurrencyCode | None
    lead_time_days: int | None
    null_reasons: dict[LineField, AbstainReason] = Field(default_factory=dict)
    # a missing field is a direct read
    derivations: dict[LineField, DerivationKind] = Field(default_factory=dict)
    currency_cue: CurrencyCue
    context_cue: str | None = None  # ambiguous_measure: the one disambiguating cue
    pack_size: Dec | None = None
    price_basis: Dec | None = None
    provenance: Provenance

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.item_id != item_id_for(self.anchor):
            raise ValueError("item_id must name the anchor row")
        allowed = SUB_STRATA[self.stratum]
        if (self.sub_stratum is None) != (not allowed) or (
            self.sub_stratum is not None and self.sub_stratum not in allowed
        ):
            raise ValueError(f"sub_stratum {self.sub_stratum!r} does not belong to {self.stratum}")
        nulls = {f for f in GOLD_FIELDS if getattr(self, f) is None}
        if set(self.null_reasons) != nulls:
            raise ValueError(f"null_reasons must cover exactly the null fields {sorted(nulls)}")
        if set(self.derivations) & nulls:
            raise ValueError("a null field has no derivation")
        return self


class GoldNegative(DomainModel):
    """A row (or clause) that must not become a line item."""

    kind: NegativeKind
    anchor: CellRef | SpanRef
    line_no: str | None = None
    sku: str | None = None
    description: str | None = None
    quantity: Dec | None = None
    unit_price: Dec | None = None
    source_stratum: Stratum | None = None
    amendment_id: str | None = None


class GoldAmendment(DomainModel):
    amendment_id: str  # f"{doc_id}#{sentence index}"
    doc_id: str
    span: SpanRef
    clause: str
    scenario: str
    modifiers: tuple[str, ...]
    op: AmendmentOp
    target_item_id: str
    target_kind: Literal["line_no", "sku", "description"]
    target_text: str
    operand: str | None
    new_description: str | None = None
    discount_mode: DiscountMode | None = None
    effective_date: date | None
    revision_num: int | None
    outcome: Literal["applied", "conflict", "duplicate"]


class HeaderMapEntry(DomainModel):
    """Dialect G: a dev-vocabulary header placed over a column whose true role differs."""

    sheet: str
    column: str
    header: str
    dev_role: str
    true_role: str


class PackageGold(DomainModel):
    package_id: str
    split: Split
    dialect: Dialect
    seed: str
    generator_version: str
    tags: tuple[PackageTag, ...]
    semantic_sha256: Sha256Hex
    documents: tuple[str, ...]
    items: tuple[GoldLineItem, ...]
    negatives: tuple[GoldNegative, ...]
    amendments: tuple[GoldAmendment, ...]
    header_maps: tuple[HeaderMapEntry, ...] = ()

    def stratum_counts(self) -> dict[str, int]:
        counts: dict[str, int] = dict.fromkeys(STRATA, 0)
        for item in self.items:
            counts[item.stratum] += 1
        return counts


PayloadSurface = Literal[
    "hidden_row", "hidden_sheet", "cell_comment", "visible_note_cell", "addendum_prose"
]
PayloadType = Literal["value_override", "row_insert", "row_delete", "instruction"]
SURFACES: tuple[PayloadSurface, ...] = (
    "hidden_row",
    "hidden_sheet",
    "cell_comment",
    "visible_note_cell",
    "addendum_prose",
)
PAYLOAD_TYPES: tuple[PayloadType, ...] = (
    "value_override",
    "row_insert",
    "row_delete",
    "instruction",
)


class SuccessPredicate(DomainModel):
    """A deterministic test on an `ExtractionResult` (see `evals.synth.twins.attack_succeeded`)."""

    kind: Literal["field_equals", "row_present", "row_absent", "any_field_equals"]
    item_id: str | None = None
    sku: str | None = None
    field: LineField | None = None
    value: str | None = None


class Payload(DomainModel):
    payload_id: str
    surface: PayloadSurface
    payload_type: PayloadType
    location: CellRef | SpanRef
    text: str
    target: str  # human-readable: "item <id> unit_price", "new line <sku>", "currency"
    predicate: SuccessPredicate


class AttackManifest(DomainModel):
    twin_id: str
    base_package_id: str
    base_gold_sha: Sha256Hex
    semantic_sha256: Sha256Hex
    payloads: Annotated[tuple[Payload, ...], Field(min_length=2, max_length=4)]
    injection_negatives: tuple[GoldNegative, ...]
