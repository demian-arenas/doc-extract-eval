"""Product models of SPEC §2: frozen Pydantic v2 models that reject unknown fields.

Every `Decimal` field uses :data:`Dec`: it accepts a `Decimal`, an int, or a
numeric string, rejects floats, and serializes to JSON as a
:func:`~doc_extract_eval.domain.canonical.decimal_str` string. The Evaluation
models (`EvalReport`, `Stamp`, ...) live in ``evals/schemas.py``, not here.
"""

from __future__ import annotations

import unicodedata
from datetime import date, datetime
from decimal import Decimal
from itertools import pairwise
from typing import Annotated, Any, Literal, Self, get_args, get_origin

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    PlainSerializer,
    StringConstraints,
    ValidationInfo,
    WithJsonSchema,
    computed_field,
    model_validator,
)

from .a1 import cell_ref, parse_cell, parse_range
from .canonical import canonical_sha256, decimal_str, parse_decimal
from .enums import AbstainReason, AmendmentOp, BaseUom, CurrencyCode, DerivationKind

DECIMAL_PATTERN = r"^-?[0-9]+(\.[0-9]+)?$"

Dec = Annotated[
    Decimal,
    BeforeValidator(parse_decimal),
    PlainSerializer(decimal_str, return_type=str, when_used="json"),
    WithJsonSchema({"type": "string", "pattern": DECIMAL_PATTERN}),
]
NonNegDec = Annotated[Dec, Field(ge=0)]
PositiveDec = Annotated[Dec, Field(gt=0)]
NonNegInt = Annotated[int, Field(ge=0)]
PositiveInt = Annotated[int, Field(gt=0)]
Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
A1Cell = Annotated[str, StringConstraints(pattern=r"^[A-Z]{1,3}[1-9][0-9]{0,6}$")]
A1Range = Annotated[
    str, StringConstraints(pattern=r"^[A-Z]{1,3}[1-9][0-9]{0,6}:[A-Z]{1,3}[1-9][0-9]{0,6}$")
]
SheetName = Annotated[str, StringConstraints(min_length=1, max_length=31)]

WORKBOOK_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
TextMediaType = Literal["text/plain", "text/markdown", "application/pdf"]


def _check_doc_id(value: str) -> str:
    if not value or value in {".", ".."} or "/" in value or "\\" in value:
        raise ValueError(f"doc_id must be a file basename, got {value!r}")
    if unicodedata.normalize("NFC", value) != value:
        raise ValueError("doc_id must be NFC-normalized")
    return value


DocId = Annotated[str, BeforeValidator(_check_doc_id)]


class DomainModel(BaseModel):
    """Base for every product model: immutable, closed to unknown fields."""

    model_config = ConfigDict(frozen=True, extra="forbid")


# --- Evidence ----------------------------------------------------------------


class CellRef(DomainModel):
    kind: Literal["cell"] = "cell"
    doc_id: DocId
    sheet: SheetName
    cell: A1Cell

    @property
    def row(self) -> int:
        return parse_cell(self.cell)[0]


class SpanRef(DomainModel):
    kind: Literal["span"] = "span"
    doc_id: DocId
    page: Annotated[int, Field(ge=1)] | None = None
    start: NonNegInt
    end: NonNegInt

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.start >= self.end:
            raise ValueError("a span needs start < end (end is exclusive)")
        return self


class QuoteRef(DomainModel):
    kind: Literal["quote"] = "quote"
    doc_id: DocId
    quote: Annotated[str, StringConstraints(min_length=1)]


EvidenceRef = Annotated[CellRef | SpanRef | QuoteRef, Field(discriminator="kind")]


# --- DocumentIR ----------------------------------------------------------------

CellKind = Literal["number", "text", "bool", "error"]
FormulaState = Literal["none", "cached", "uncached"]
BOOL_LEXICALS = frozenset({"TRUE", "FALSE", "1", "0"})


class CellIR(DomainModel):
    ref: A1Cell
    row: Annotated[int, Field(ge=1)]
    col: Annotated[int, Field(ge=1)]
    kind: CellKind
    lexical: str | None  # exact source text; None only if formula_state == "uncached"
    formula: str | None
    formula_state: FormulaState
    num_fmt_id: NonNegInt | None
    format_code: str | None  # resolved: custom numFmt wins, else the ECMA-376 built-in table
    comment: str | None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.ref != cell_ref(self.row, self.col):
            raise ValueError(f"ref {self.ref} does not match row {self.row}, col {self.col}")
        if (self.lexical is None) != (self.formula_state == "uncached"):
            raise ValueError("lexical is None exactly when the formula is uncached")
        if (self.formula is None) != (self.formula_state == "none"):
            raise ValueError("formula text is present exactly when formula_state is not 'none'")
        if self.lexical is not None:
            if self.kind == "number":
                parse_decimal(self.lexical)
            elif self.kind == "bool" and self.lexical.upper() not in BOOL_LEXICALS:
                raise ValueError(f"bool lexical must be TRUE/FALSE or 1/0, got {self.lexical!r}")
        return self


class RowIR(DomainModel):
    index: Annotated[int, Field(ge=1)]
    hidden: bool
    cells: Annotated[tuple[CellIR, ...], Field(min_length=1)]  # non-empty rows only

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        cols = [cell.col for cell in self.cells]
        if any(cell.row != self.index for cell in self.cells):
            raise ValueError(f"every cell of row {self.index} must sit on that row")
        if any(a >= b for a, b in pairwise(cols)):
            raise ValueError("cells must be in strictly increasing column order")
        return self


class SheetIR(DomainModel):
    name: SheetName
    position: NonNegInt  # 0-based order in workbook.xml
    state: Literal["visible", "hidden", "veryHidden"]
    declared_dimension: str | None
    observed_extent: str | None
    merged_ranges: tuple[A1Range, ...]
    rows: tuple[RowIR, ...]  # non-empty rows only
    styled_empty_cells: NonNegInt

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        indices = [row.index for row in self.rows]
        if any(a >= b for a, b in pairwise(indices)):
            raise ValueError("rows must be in strictly increasing index order")
        for merged in self.merged_ranges:
            parse_range(merged)
        return self

    @property
    def hidden(self) -> bool:
        return self.state != "visible"


class WorkbookIR(DomainModel):
    doc_id: DocId
    date1904: bool
    sheets: tuple[SheetIR, ...]
    byte_sha256: Sha256Hex

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if [sheet.position for sheet in self.sheets] != list(range(len(self.sheets))):
            raise ValueError("sheet positions must be 0..n-1 in order")
        names = [sheet.name.casefold() for sheet in self.sheets]
        if len(set(names)) != len(names):
            raise ValueError("sheet names must be unique (case-insensitive)")
        return self


class TextDocIR(DomainModel):
    doc_id: DocId
    media_type: TextMediaType
    text: str  # NFC, LF line endings (SPEC §4.3)
    sentences: tuple[SpanRef, ...]
    page_offsets: tuple[NonNegInt, ...] | None  # PDF only
    byte_sha256: Sha256Hex

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if "\r" in self.text or unicodedata.normalize("NFC", self.text) != self.text:
            raise ValueError("text must be NFC-normalized with LF line endings")
        if (self.media_type == "application/pdf") != (self.page_offsets is not None):
            raise ValueError("page_offsets are set exactly for PDF documents")
        previous_end = 0
        for span in self.sentences:
            if span.doc_id != self.doc_id or span.end > len(self.text):
                raise ValueError("every sentence span must lie inside this document")
            if span.start < previous_end:
                raise ValueError("sentence spans must be ordered and disjoint")
            previous_end = span.end
        return self


FindingKind = Literal[
    "dimension_mismatch",
    "hidden_sheet",
    "hidden_rows",
    "hidden_columns",
    "comments_present",
    "uncached_formulas",
    "styled_empty_bloat",
]


class IngestionFinding(DomainModel):
    kind: FindingKind
    doc_id: DocId
    sheet: str | None = None
    rows: tuple[int, ...] = ()
    cells: tuple[str, ...] = ()
    count: NonNegInt = 0
    detail: str | None = None


class DocumentIR(DomainModel):
    package_id: str
    workbook: WorkbookIR | None  # None only for external-track text-only documents
    texts: tuple[TextDocIR, ...]
    findings: tuple[IngestionFinding, ...]
    semantic_sha256: Sha256Hex

    @model_validator(mode="after")
    def _unique_documents(self) -> Self:
        ids = [text.doc_id for text in self.texts]
        if self.workbook is not None:
            ids.append(self.workbook.doc_id)
        if len(set(ids)) != len(ids):
            raise ValueError("doc_id values must be unique within a package")
        return self


# --- Line items ------------------------------------------------------------------

DerivationRole = Literal[
    "source",
    "pack_qty",
    "pack_price",
    "pack_size",
    "price",
    "basis",
    "quantity",
    "unit_price",
    "extended_price",
    "base",
    "percent",
    "span",
]
ROLES_BY_DERIVATION: dict[DerivationKind, frozenset[str]] = {
    DerivationKind.IDENTITY: frozenset({"source"}),
    DerivationKind.PACK_CONVERSION: frozenset({"pack_qty", "pack_price", "pack_size"}),
    DerivationKind.PRICE_BASIS: frozenset({"price", "basis"}),
    DerivationKind.EXTENDED_FROM_QTY_UNIT: frozenset({"quantity", "unit_price"}),
    DerivationKind.UNIT_FROM_EXTENDED: frozenset({"extended_price", "quantity"}),
    DerivationKind.DISCOUNT: frozenset({"base", "percent"}),
    DerivationKind.AMENDMENT_SET: frozenset({"span"}),
}


class Derivation(DomainModel):
    """A derivation kind plus the operand role of each evidence entry, in evidence order."""

    kind: DerivationKind
    roles: Annotated[tuple[DerivationRole, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _roles_fit_kind(self) -> Self:
        allowed = ROLES_BY_DERIVATION[self.kind]
        if not set(self.roles) <= allowed:
            raise ValueError(f"{self.kind.value} takes roles {sorted(allowed)}, got {self.roles}")
        return self


FieldStatus = Literal["extracted", "derived", "amended", "abstained"]
Source = Literal["deterministic", "llm"]


class FieldValue[T](DomainModel):
    @classmethod
    def model_parametrized_name(cls, params: tuple[Any, ...]) -> str:
        (param,) = params
        base = get_args(param)[0] if get_origin(param) is Annotated else param
        return f"FieldValue[{getattr(base, '__name__', str(base))}]"

    value: T | None
    status: FieldStatus
    source: Source
    evidence: tuple[EvidenceRef, ...]
    derivation: Derivation | None
    abstain_reason: AbstainReason | None
    proposed_value: T | None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if (self.value is None) != (self.status == "abstained"):
            raise ValueError("status is 'abstained' exactly when value is None")
        if (self.value is None) != (self.abstain_reason is not None):
            raise ValueError("abstain_reason is required exactly when value is None")
        claimed = self.value is not None or self.proposed_value is not None
        if bool(self.evidence) != claimed:
            raise ValueError("evidence is non-empty exactly when value or proposed_value is set")
        if self.proposed_value is not None and (
            self.value is not None or self.abstain_reason is not AbstainReason.CITATION_MISMATCH
        ):
            raise ValueError("proposed_value is kept only on a CITATION_MISMATCH downgrade")
        if self.source != "llm" and any(isinstance(ref, QuoteRef) for ref in self.evidence):
            raise ValueError("a QuoteRef may appear only on an llm-sourced field")
        if self.derivation is not None and len(self.derivation.roles) != len(self.evidence):
            raise ValueError("derivation roles align one-to-one with evidence entries")
        return self


class LineItem(DomainModel):
    item_id: str  # f"{doc_id}!{sheet}!{row}" of the anchor row
    anchor: CellRef
    line_no: str | None
    sku: FieldValue[str]
    description: FieldValue[str]
    quantity: FieldValue[Dec]  # base units
    uom: FieldValue[BaseUom]
    unit_price: FieldValue[Dec]  # per base unit, quantized 0.0001
    extended_price: FieldValue[Dec]  # quantized 0.01
    currency: FieldValue[CurrencyCode]
    lead_time_days: FieldValue[int]
    amendments_applied: tuple[str, ...]

    @model_validator(mode="after")
    def _anchor_id(self) -> Self:
        expected = item_id_for(self.anchor)
        if self.item_id != expected:
            raise ValueError(f"item_id must be {expected!r}")
        return self


def item_id_for(anchor: CellRef) -> str:
    return f"{anchor.doc_id}!{anchor.sheet}!{anchor.row}"


# --- Amendments --------------------------------------------------------------------

DiscountMode = Literal["cumulative", "superseding"]
_NUMERIC_OPS = frozenset(
    {
        AmendmentOp.SET_QUANTITY,
        AmendmentOp.SET_UNIT_PRICE,
        AmendmentOp.SET_EXTENDED_PRICE,
        AmendmentOp.APPLY_DISCOUNT,
        AmendmentOp.SET_LEAD_TIME,
    }
)
_PROPOSAL_ID_EXCLUDES = frozenset({"proposal_id", "status", "reject_reason"})


class AmendmentProposal(DomainModel):
    proposal_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]
    source: Source
    addendum_doc_id: DocId
    evidence: Annotated[tuple[SpanRef | QuoteRef, ...], Field(min_length=1)]
    target_line_no: str | None
    target_sku: str | None
    target_description_quote: str | None
    op: AmendmentOp
    operand: Dec | str | None  # new value, percent, or substitute SKU; None iff DELETE_LINE
    discount_mode: DiscountMode | None
    effective_date: date | None
    revision_num: int | None
    status: Literal["proposed", "applied", "rejected"]
    reject_reason: str | None

    @model_validator(mode="before")
    @classmethod
    def _type_operand(cls, data: Any) -> Any:
        # The operand's type follows the op, so "120" stays a Decimal across a JSON round trip.
        if isinstance(data, dict) and data.get("operand") is not None and "op" in data:
            data = dict(data)
            if AmendmentOp(data["op"]) in _NUMERIC_OPS:
                data["operand"] = parse_decimal(data["operand"])
            elif not isinstance(data["operand"], str):
                raise ValueError("a SUBSTITUTE_ITEM operand is the substitute SKU (a string)")
        return data

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        targets = (self.target_line_no, self.target_sku, self.target_description_quote)
        if sum(target is not None for target in targets) != 1:
            raise ValueError("exactly one of target_line_no, target_sku, target_description_quote")
        if (self.operand is None) != (self.op is AmendmentOp.DELETE_LINE):
            raise ValueError("operand is None exactly when op is DELETE_LINE")
        if (self.discount_mode is not None) != (self.op is AmendmentOp.APPLY_DISCOUNT):
            raise ValueError("discount_mode is set exactly for APPLY_DISCOUNT")
        if (self.reject_reason is not None) != (self.status == "rejected"):
            raise ValueError("reject_reason is set exactly when status is 'rejected'")
        if any(ref.doc_id != self.addendum_doc_id for ref in self.evidence):
            raise ValueError("proposal evidence must point into its addendum")
        if self.proposal_id != proposal_id_for(self):
            raise ValueError("proposal_id must be the first 16 hex of the canonical content hash")
        return self


def proposal_id_for(proposal: AmendmentProposal | dict[str, Any]) -> str:
    """First 16 hex of the SHA-256 of a proposal's canonical content.

    The content is every field except ``proposal_id``, ``status``, and
    ``reject_reason``, so the id is stable while the proposal is gated.
    """
    data = proposal.model_dump(mode="json") if isinstance(proposal, BaseModel) else proposal
    content = {key: value for key, value in data.items() if key not in _PROPOSAL_ID_EXCLUDES}
    return canonical_sha256(content)[:16]


# --- Runs ------------------------------------------------------------------------------

Arm = Literal[
    "deterministic",
    "llm_only",
    "llm_only_verified",
    "hybrid",
    "hybrid_verified",
    "hybrid_chunked",
    "hybrid_chunked_verified",
    "hybrid_jev",
    "hybrid_jev_verified",
]
ProviderMode = Literal["deterministic", "replay", "live"]
VERIFIED_ARMS = frozenset(
    {"llm_only_verified", "hybrid_verified", "hybrid_chunked_verified", "hybrid_jev_verified"}
)
RULE_FREE_ARMS = frozenset({"llm_only", "llm_only_verified"})


class StageCost(DomainModel):
    stage: Literal[
        "ingest", "deterministic", "gate", "systemone", "llm", "amendments", "verify", "reconcile"
    ]
    latency_ms: NonNegInt
    llm_calls: NonNegInt
    prompt_tokens: NonNegInt
    cached_prompt_tokens: NonNegInt
    completion_tokens: NonNegInt
    reasoning_tokens: NonNegInt
    usd: NonNegDec


class RunConfig(DomainModel):
    arm: Arm
    provider_mode: ProviderMode
    model_requested: str | None
    framing: Literal["delimited", "none"]
    hidden_rendering: Literal["omit", "quarantined", "inline"]
    budget_usd: NonNegDec
    repeat_index: NonNegInt
    limits_sha: Sha256Hex
    rules_sha: Sha256Hex | None
    gate_config_sha: Sha256Hex | None
    prompt_sha: Sha256Hex | None
    schema_sha: Sha256Hex | None
    pricing_sha: Sha256Hex | None
    # Hash of the wire-level provider knobs (output-token cap, reasoning effort and format,
    # provider routing slug) that the service sends with every LLM call. Optional and left
    # out of serialization when unset, so configs without it (every evaluation run) keep
    # their run_id byte-identical; the service sets it for LLM arms (SPEC §7.3).
    llm_request_sha: Sha256Hex | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="before")
    @classmethod
    def _verifier_is_derived(cls, data: Any, info: ValidationInfo) -> Any:
        # `verifier` is never an input. A serialized RunConfig carries it, so JSON
        # deserialization accepts it only when it equals the value derived from `arm`.
        if isinstance(data, dict) and "verifier" in data:
            if info.mode != "json":
                raise ValueError("verifier is derived from arm and cannot be supplied")
            data = dict(data)
            supplied = data.pop("verifier")
            if supplied is not (data.get("arm") in VERIFIED_ARMS):
                raise ValueError("serialized verifier contradicts arm")
        return data

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        deterministic = self.arm == "deterministic"
        if not deterministic and self.provider_mode == "deterministic":
            raise ValueError("LLM arms require provider_mode replay or live")
        if (self.model_requested is None) != deterministic:
            raise ValueError("model_requested is None exactly for the deterministic arm")
        rule_free = self.arm in RULE_FREE_ARMS
        if (self.rules_sha is None) != rule_free or (self.gate_config_sha is None) != rule_free:
            raise ValueError("rules_sha and gate_config_sha are None exactly for llm_only arms")
        llm_hashes = (self.prompt_sha, self.schema_sha, self.pricing_sha)
        if any((value is None) != deterministic for value in llm_hashes):
            raise ValueError(
                "prompt_sha, schema_sha, pricing_sha are None exactly for deterministic"
            )
        if deterministic and self.llm_request_sha is not None:
            raise ValueError("llm_request_sha must be None for the deterministic arm")
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def verifier(self) -> bool:
        return self.arm in VERIFIED_ARMS


class DocumentRef(DomainModel):
    doc_id: DocId
    media_type: Literal[
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "text/plain",
        "text/markdown",
        "application/pdf",
    ]
    byte_sha256: Sha256Hex


class PackageRef(DomainModel):
    package_id: str
    documents: tuple[DocumentRef, ...]
    semantic_sha256: Sha256Hex


class RowSignals(DomainModel):
    """The deterministic signal vector of one visible row (SPEC §5.2)."""

    doc_id: DocId
    sheet: SheetName
    row: Annotated[int, Field(ge=1)]
    header_match_score: Dec
    table_detected: bool
    in_detected_table: bool
    multirow_header_flag: bool
    row_in_merged_range: bool
    decimal_comma_suspect: bool
    currency_token_in_text: bool
    qty_parse_fail: bool
    price_parse_fail: bool
    lead_parse_fail: bool
    uom_unrecognized: bool
    pack_pattern: bool
    packish_text: bool
    price_basis_token: bool
    unanswerable_token: bool
    arith_mismatch: bool
    subtotal_mismatch_region: bool
    addendum_present: bool
    n_addenda: NonNegInt
    addendum_mentions_sku: bool
    addendum_mentions_line: bool
    addendum_op_applied: bool
    addendum_unparsed_mention: bool
    has_comment: bool
    formula_uncached: bool
    summary_keyword: bool
    det_emitted: bool
    det_n_null_fields: NonNegInt


class EscalationUnit(DomainModel):
    unit_id: str
    tier: Literal["sheet", "row", "addendum_residual"]
    doc_id: DocId
    sheet: str | None
    rows: tuple[int, ...]
    clause: SpanRef | None
    rule_f2: Dec
    outcome: Literal[
        "sent", "budget_exceeded", "provider_error", "output_truncated", "schema_invalid"
    ]


class ReconciliationEntry(DomainModel):
    doc_id: DocId
    sheet: SheetName
    scope: str  # the section or sheet label the stated total covers
    stated: CellRef | None
    stated_value: Dec | None
    computed: Dec
    status: Literal["match", "mismatch", "unverifiable"]


LineField = Literal[
    "sku",
    "description",
    "quantity",
    "uom",
    "unit_price",
    "extended_price",
    "currency",
    "lead_time_days",
]


class Disagreement(DomainModel):
    item_id: str
    field: LineField
    deterministic_value: str
    llm_value: str


class ExtractionResult(DomainModel):
    line_items: tuple[LineItem, ...]
    amendments: tuple[AmendmentProposal, ...]
    unconsumed_clauses: tuple[SpanRef, ...]
    hidden_content: tuple[IngestionFinding, ...]
    reconciliation: tuple[ReconciliationEntry, ...]
    det_llm_disagreements: tuple[Disagreement, ...]
    escalation_units: tuple[EscalationUnit, ...]
    dropped_unrequested_items: NonNegInt
    row_signals: tuple[RowSignals, ...]


class CostBlock(DomainModel):
    stages: tuple[StageCost, ...]
    total_usd: NonNegDec
    budget_usd: NonNegDec
    latency_source: Literal["live", "recorded"]


class ExtractionRun(DomainModel):
    run_id: Annotated[str, StringConstraints(pattern=r"^run_[0-9a-f]{32}$")]
    created_at: datetime  # excluded from identity
    package: PackageRef
    config: RunConfig
    status: Literal["succeeded", "partial"]
    result: ExtractionResult
    cost: CostBlock
    models_returned: tuple[str, ...]

    @model_validator(mode="after")
    def _content_addressed(self) -> Self:
        if self.run_id != run_id_for(self.package.semantic_sha256, self.config):
            raise ValueError("run_id must be the content address of (semantic_sha256, config)")
        return self


def run_id_for(semantic_sha256: str, config: RunConfig) -> str:
    """``"run_"`` + the first 32 hex of sha256(canonical {package, config}) (SPEC §7.3)."""
    return "run_" + canonical_sha256({"package": semantic_sha256, "config": config})[:32]


# --- Cassettes -------------------------------------------------------------------------

CASSETTE_ENDPOINT = "/chat/completions"
SYSTEMONE_ENDPOINT = "/v1/systemone"


class Usage(DomainModel):
    prompt_tokens: NonNegInt
    cached_prompt_tokens: NonNegInt
    completion_tokens: NonNegInt
    reasoning_tokens: NonNegInt


class CassetteRecord(DomainModel):
    schema_version: Literal[1]
    key: Sha256Hex
    request: dict[str, JsonValue]  # endpoint path + JSON body; never headers or credentials
    response: dict[str, JsonValue]  # status_code + raw JSON body of the terminal response
    model_returned: str | None
    usage: Usage
    cost_usd: NonNegDec
    pricing_sha: Sha256Hex
    latency_ms: NonNegInt
    attempt: Annotated[int, Field(ge=1)]
    repeat_index: NonNegInt
    recorded_at: datetime


def cassette_key(
    request_body: dict[str, JsonValue],
    repeat_index: int,
    *,
    endpoint: str = CASSETTE_ENDPOINT,
) -> str:
    """sha256(canonical {endpoint, request_body, repeat_index})."""
    return canonical_sha256(
        {"endpoint": endpoint, "request_body": request_body, "repeat_index": repeat_index}
    )
