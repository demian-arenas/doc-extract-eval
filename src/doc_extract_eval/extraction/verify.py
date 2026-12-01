"""The deterministic citation verifier (SPEC §5.7).

`verify` is pure. It reads only the result, the `DocumentIR`, and the versioned
general-domain tables of `domain.lexicon`. It checks every non-null field with
``source="llm"`` in topological order (base, then amendment-derived, then
sibling-derived fields), downgrades each failed claim to an explicit
`CITATION_MISMATCH` abstention that keeps its proposed value and evidence,
removes LLM items anchored in hidden content, and rejects LLM amendment
proposals that fail the clause checks. On deterministic fields it is an
invariant check: a failure there is a bug and raises.
"""

from __future__ import annotations

import re
import threading
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from functools import cached_property
from typing import Any, Final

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
    CellIR,
    CellRef,
    DocumentIR,
    EvidenceRef,
    ExtractionResult,
    FieldValue,
    IngestionFinding,
    LineItem,
    QuoteRef,
    RowIR,
    SheetIR,
    SpanRef,
    TextDocIR,
)

LINE_FIELDS: Final = (
    "sku",
    "description",
    "quantity",
    "uom",
    "unit_price",
    "extended_price",
    "currency",
    "lead_time_days",
)
K = DerivationKind
BASE_KINDS: Final = frozenset({K.IDENTITY, K.PACK_CONVERSION, K.PRICE_BASIS})
AMENDED_KINDS: Final = frozenset({K.DISCOUNT, K.AMENDMENT_SET})
SIBLING_KINDS: Final = frozenset({K.EXTENDED_FROM_QTY_UNIT, K.UNIT_FROM_EXTENDED})
TIERS: Final = (BASE_KINDS, AMENDED_KINDS, SIBLING_KINDS)
ALLOWED_KINDS: Final[Mapping[str, frozenset[DerivationKind]]] = {
    "sku": frozenset({K.IDENTITY, K.AMENDMENT_SET}),
    "description": frozenset({K.IDENTITY, K.AMENDMENT_SET}),
    "quantity": frozenset({K.IDENTITY, K.PACK_CONVERSION, K.AMENDMENT_SET}),
    "uom": frozenset({K.IDENTITY}),
    "unit_price": frozenset(
        {
            K.IDENTITY,
            K.PACK_CONVERSION,
            K.PRICE_BASIS,
            K.DISCOUNT,
            K.AMENDMENT_SET,
            K.UNIT_FROM_EXTENDED,
        }
    ),
    "extended_price": frozenset({K.IDENTITY, K.AMENDMENT_SET, K.EXTENDED_FROM_QTY_UNIT}),
    "currency": frozenset({K.IDENTITY}),
    "lead_time_days": frozenset({K.IDENTITY, K.AMENDMENT_SET}),
}
OP_CUES: Final[Mapping[AmendmentOp, tuple[str, ...]]] = {
    AmendmentOp.SET_QUANTITY: ("quantity", "quantities", "qty"),
    AmendmentOp.SET_UNIT_PRICE: ("unit price", "price each", "unit rate", "rate", "price"),
    AmendmentOp.SET_EXTENDED_PRICE: (
        "line total",
        "total price",
        "line value",
        "extended",
        "amount",
        "total",
    ),
    AmendmentOp.APPLY_DISCOUNT: ("discount", "rebate", "reduction"),
    AmendmentOp.DELETE_LINE: (
        "cancelled",
        "canceled",
        "cancel",
        "deleted",
        "delete",
        "removed",
        "remove",
        "withdrawn",
        "withdraw",
        "omitted",
        "omit",
    ),
    AmendmentOp.SUBSTITUTE_ITEM: (
        "replace",
        "replaced",
        "substitute",
        "substituted",
        "exchanged",
        "exchange",
    ),
    AmendmentOp.SET_LEAD_TIME: ("lead time", "lead-time", "delivery", "dispatch", "ships"),
}
DESCRIPTION_TARGET_JACCARD: Final = Decimal("0.8")
HIDDEN_ITEM_DETAIL: Final = "an llm line item anchored in hidden content was removed by verify"


class VerifierInvariantError(AssertionError):
    """A deterministic claim failed verification.

    Deterministic evidence is built under the same rules, so this is always a bug.
    """


# --- Document index and evidence resolution -------------------------------------------------------


@dataclass(frozen=True)
class _Cell:
    sheet: SheetIR
    row: RowIR
    cell: CellIR

    @property
    def hidden(self) -> bool:
        return self.sheet.hidden or self.row.hidden

    @property
    def lexical(self) -> str:
        assert self.cell.lexical is not None
        return self.cell.lexical


@dataclass(frozen=True)
class _Resolved:
    ref: CellRef | SpanRef
    cell: _Cell | None  # None for a span
    text: str  # the cell's lexical (never its comment) or the span's text


def _collapse(text: str) -> tuple[str, list[int]]:
    """Whitespace-collapsed text and, per collapsed character, its source offset."""
    out: list[str] = []
    origin: list[int] = []
    in_space = False
    for index, char in enumerate(text):
        if char.isspace():
            if not in_space:
                out.append(" ")
                origin.append(index)
            in_space = True
        else:
            out.append(char)
            origin.append(index)
            in_space = False
    return "".join(out), origin


class DocumentIndex:
    """Lookups over one `DocumentIR`: cells, rows, sheet locales, and quote resolution."""

    def __init__(self, ir: DocumentIR) -> None:
        self.ir = ir
        self.cells: dict[tuple[str, str, str], _Cell] = {}
        self.rows: dict[tuple[str, str, int], RowIR] = {}
        self.sheets: dict[tuple[str, str], SheetIR] = {}
        self.texts = {text.doc_id: text for text in ir.texts}
        self.text_order = {text.doc_id: position for position, text in enumerate(ir.texts)}
        self._separators: dict[tuple[str, str], nz.DecimalSeparator] = {}
        self._collapsed: dict[str, tuple[str, list[int]]] = {}
        workbook = ir.workbook
        if workbook is not None:
            for sheet in workbook.sheets:
                self.sheets[(workbook.doc_id, sheet.name)] = sheet
                for row in sheet.rows:
                    self.rows[(workbook.doc_id, sheet.name, row.index)] = row
                    for cell in row.cells:
                        self.cells[(workbook.doc_id, sheet.name, cell.ref)] = _Cell(
                            sheet, row, cell
                        )

    def separator(self, doc_id: str, sheet: str) -> nz.DecimalSeparator:
        key = (doc_id, sheet)
        if key not in self._separators:
            found = self.sheets.get(key)
            lexicals = (
                cell.lexical
                for row in (found.rows if found else ())
                for cell in row.cells
                if cell.kind == "text" and cell.lexical is not None
            )
            self._separators[key] = nz.detect_separator(lexicals)
        return self._separators[key]

    def anchor_hidden(self, anchor: CellRef) -> bool:
        sheet = self.sheets.get((anchor.doc_id, anchor.sheet))
        if sheet is None:
            return False
        row = self.rows.get((anchor.doc_id, anchor.sheet, anchor.row))
        return sheet.hidden or (row is not None and row.hidden)

    def resolve_quote(self, doc_id: str, quote: str) -> SpanRef | None:
        """The unique occurrence of ``quote`` after whitespace collapse, as a `SpanRef`."""
        doc = self.texts.get(doc_id)
        needle = " ".join(quote.split())
        if doc is None or not needle:
            return None
        if doc_id not in self._collapsed:
            self._collapsed[doc_id] = _collapse(doc.text)
        haystack, origin = self._collapsed[doc_id]
        first = haystack.find(needle)
        if first < 0 or haystack.find(needle, first + 1) >= 0:
            return None
        start, end = origin[first], origin[first + len(needle) - 1] + 1
        return SpanRef(doc_id=doc_id, page=_page(doc, start), start=start, end=end)

    def resolve(self, ref: EvidenceRef) -> _Resolved | None:
        if isinstance(ref, CellRef):
            hit = self.cells.get((ref.doc_id, ref.sheet, ref.cell))
            if hit is None or hit.cell.lexical is None:
                return None
            return _Resolved(ref, hit, hit.cell.lexical)
        span = self.resolve_quote(ref.doc_id, ref.quote) if isinstance(ref, QuoteRef) else ref
        if span is None:
            return None
        doc = self.texts.get(span.doc_id)
        if doc is None or not 0 <= span.start < span.end <= len(doc.text):
            return None
        return _Resolved(span, None, doc.text[span.start : span.end])

    def clause_of(self, span: SpanRef) -> SpanRef | None:
        """The sentence (clause) of its addendum that contains ``span``."""
        doc = self.texts.get(span.doc_id)
        if doc is None:
            return None
        for sentence in doc.sentences:
            if sentence.start <= span.start and span.end <= sentence.end:
                return sentence
        return None

    def text_of(self, span: SpanRef) -> str:
        return self.texts[span.doc_id].text[span.start : span.end]

    @cached_property
    def workbook_id(self) -> str | None:
        return None if self.ir.workbook is None else self.ir.workbook.doc_id


def _page(doc: TextDocIR, offset: int) -> int | None:
    if doc.page_offsets is None:
        return None
    return max(bisect_right(list(doc.page_offsets), offset), 1)


# --- Field checks ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Entry:
    role: str
    resolved: _Resolved
    context: nz.ContextToken | None  # set when the entry is a context cell


def _is_local(cell: _Cell, anchor: CellRef) -> bool:
    return cell.sheet.name == anchor.sheet and cell.row.index == anchor.row


def _context(cell: _Cell, anchor: CellRef) -> nz.ContextToken | None:
    if cell.hidden or cell.sheet.name != anchor.sheet or cell.row.index >= anchor.row:
        return None
    if cell.cell.kind != "text":
        return None
    return nz.context_token(cell.lexical)


def _context_allowed(name: str, kind: DerivationKind, role: str) -> bool:
    if name in {"currency", "uom", "lead_time_days"}:
        return kind is K.IDENTITY
    return kind is K.PRICE_BASIS and role == "basis"


def _entries(
    name: str, value: FieldValue[Any], anchor: CellRef, index: DocumentIndex
) -> tuple[DerivationKind, list[_Entry]] | None:
    """Resolve and locate every evidence entry; None if any one fails steps 1 and 2."""
    kind = value.derivation.kind if value.derivation is not None else K.IDENTITY
    roles = (
        value.derivation.roles
        if value.derivation is not None
        else ("source",) * len(value.evidence)
    )
    if kind not in ALLOWED_KINDS[name] or not value.evidence:
        return None
    entries: list[_Entry] = []
    for ref, role in zip(value.evidence, roles, strict=True):
        resolved = index.resolve(ref)
        if resolved is None:
            return None
        cell = resolved.cell
        if cell is None:
            if kind not in AMENDED_KINDS and kind not in SIBLING_KINDS:
                return None  # addendum spans support only discount and amendment_set
            entries.append(_Entry(role, resolved, None))
            continue
        if cell.hidden or anchor.doc_id != resolved.ref.doc_id:
            return None
        if _is_local(cell, anchor):
            entries.append(_Entry(role, resolved, None))
            continue
        token = _context(cell, anchor) if _context_allowed(name, kind, role) else None
        if token is None:
            return None
        entries.append(_Entry(role, resolved, token))
    return kind, entries


def _sep(entry: _Entry, index: DocumentIndex) -> nz.DecimalSeparator:
    ref = entry.resolved.ref
    if isinstance(ref, CellRef):
        return index.separator(ref.doc_id, ref.sheet)
    return nz.clause_separator(entry.resolved.text)


def _number(entry: _Entry, index: DocumentIndex) -> Decimal | None:
    cell = entry.resolved.cell
    if cell is None or entry.context is not None:
        return None
    return nz.read_number(cell.lexical, cell.cell.kind, _sep(entry, index))


def _quantized(name: str, value: Decimal) -> Decimal:
    if name == "unit_price":
        return quantize_unit_price(value)
    if name == "extended_price":
        return quantize_extended_price(value)
    return value


def _single(values: Sequence[Any]) -> Any:
    return values[0] if len(values) == 1 else None


def _by_role(entries: Sequence[_Entry], *roles: str) -> dict[str, list[_Entry]] | None:
    grouped: dict[str, list[_Entry]] = {role: [] for role in roles}
    for entry in entries:
        if entry.role not in grouped:
            return None
        grouped[entry.role].append(entry)
    return grouped


def _identity(name: str, claimed: Any, entries: Sequence[_Entry], index: DocumentIndex) -> bool:
    if any(entry.resolved.cell is None for entry in entries):
        return False
    if name in {"sku", "description"}:
        return all(
            entry.context is None and nz.norm(entry.resolved.text) == nz.norm(str(claimed))
            for entry in entries
        )
    if name in {"quantity", "unit_price", "extended_price"}:
        readings = [_number(entry, index) for entry in entries]
        return all(r is not None and _quantized(name, r) == claimed for r in readings)
    if name == "uom":
        return all(
            (entry.context.uom if entry.context is not None else nz.read_uom(entry.resolved.text))
            == claimed
            for entry in entries
        )
    if name == "currency":
        return all(_currency(entry) == claimed for entry in entries)
    if name == "lead_time_days":
        local = [entry for entry in entries if entry.context is None]
        units = [entry.context.lead_unit for entry in entries if entry.context is not None]
        if len(local) != 1 or len(units) > 1 or None in units:
            return False
        cell = local[0].resolved.cell
        assert cell is not None
        column_unit = _column_lead_unit(cell, index)
        if units and column_unit is not None and units[0] != column_unit:
            return False
        unit = units[0] if units else column_unit
        return bool(nz.read_lead_days(cell.lexical, cell.cell.kind, unit) == claimed)
    return False


def _column_lead_unit(cell: _Cell, index: DocumentIndex) -> nz.LeadUnit | None:
    """The lead-time unit named by the nearest context cell above, in the same column.

    A bare integer is days unless a context cell names weeks; reading the column's
    own label keeps an uncited weeks header from verifying a value as days.
    """
    for row in reversed(cell.sheet.rows):
        if row.index >= cell.row.index or row.hidden:
            continue
        above = next((c for c in row.cells if c.col == cell.cell.col), None)
        if above is None or above.kind != "text" or above.lexical is None:
            continue
        token = nz.context_token(above.lexical)
        if token is not None and token.kind == "lead_unit":
            return token.lead_unit
    return None


def _currency(entry: _Entry) -> Any:
    if entry.context is not None:
        return entry.context.currency
    cell = entry.resolved.cell
    assert cell is not None
    found = nz.read_currency(cell.lexical)
    if found is None and cell.cell.kind == "number":
        found = nz.format_code_currency(cell.cell.format_code)
    return found


def _pack_conversion(
    name: str, claimed: Decimal, entries: Sequence[_Entry], index: DocumentIndex
) -> bool:
    operand_role = "pack_qty" if name == "quantity" else "pack_price"
    grouped = _by_role(entries, operand_role, "pack_size")
    if grouped is None or len(grouped[operand_role]) != 1 or len(grouped["pack_size"]) != 1:
        return False
    operand_entry, size_entry = grouped[operand_role][0], grouped["pack_size"][0]
    if operand_entry.resolved.cell is None or size_entry.resolved.cell is None:
        return False
    size = nz.read_pack_size(size_entry.resolved.text)
    operand = _number(operand_entry, index)
    if operand is None and name == "quantity":
        operand = nz.read_pack_count(operand_entry.resolved.text)
    if size is None or operand is None:
        return False
    if name == "quantity":
        return exact_mul(operand, size) == claimed
    return quantize_unit_price(exact_div(operand, size)) == claimed


def _price_basis(claimed: Decimal, entries: Sequence[_Entry], index: DocumentIndex) -> bool:
    grouped = _by_role(entries, "price", "basis")
    if grouped is None or len(grouped["price"]) != 1 or len(grouped["basis"]) != 1:
        return False
    price_entry, basis_entry = grouped["price"][0], grouped["basis"][0]
    price_cell = price_entry.resolved.cell
    if price_cell is None or price_entry.context is not None:
        return False
    price = nz.read_price(price_cell.lexical, price_cell.cell.kind, _sep(price_entry, index))
    if basis_entry.context is not None:
        basis = basis_entry.context.basis
    elif basis_entry.resolved.cell is not None:
        cell = basis_entry.resolved.cell
        basis = nz.read_basis(cell.lexical, cell.cell.kind, _sep(basis_entry, index))
    else:
        basis = None
    if price is None or basis is None or basis <= 0:
        return False
    return quantize_unit_price(exact_div(price, basis)) == claimed


def _discount(claimed: Decimal, entries: Sequence[_Entry], index: DocumentIndex) -> bool:
    grouped = _by_role(entries, "base", "percent")
    if grouped is None or len(grouped["base"]) != 1 or not grouped["percent"]:
        return False
    base_entry = grouped["base"][0]
    if base_entry.resolved.cell is not None:
        base = _number(base_entry, index)
    else:
        base = _single(nz.clause_numbers(base_entry.resolved.text))
    if base is None:
        return False
    steps: list[tuple[tuple[int, int], Decimal, bool]] = []
    for entry in grouped["percent"]:
        ref = entry.resolved.ref
        if not isinstance(ref, SpanRef):
            return False
        percent = _single(nz.clause_percents(entry.resolved.text))
        if percent is None or not Decimal(0) < percent < Decimal(100):
            return False
        clause = index.clause_of(ref)
        cue_text = index.text_of(clause) if clause is not None else entry.resolved.text
        order = (index.text_order.get(ref.doc_id, -1), ref.start)
        steps.append((order, percent, nz.has_superseding_cue(cue_text)))
    factor = Decimal(1)
    for _, percent, superseding in sorted(steps, key=lambda step: step[0]):
        step = 1 - exact_div(percent, Decimal(100))
        factor = step if superseding else exact_mul(factor, step)
    return quantize_unit_price(exact_mul(base, factor)) == claimed


def _amendment_set(name: str, claimed: Any, entries: Sequence[_Entry]) -> bool:
    if len(entries) != 1 or entries[0].role != "span" or entries[0].resolved.cell is not None:
        return False
    text = entries[0].resolved.text
    if name in {"sku", "description"}:
        return nz.token_aligned(str(claimed), text)
    if name in {"quantity", "unit_price", "extended_price"}:
        literal = _single(nz.clause_numbers(text))
        return literal is not None and _quantized(name, literal) == claimed
    if name == "lead_time_days":
        return bool(_single(nz.clause_lead_days(text)) == claimed)
    return False


def _sibling(
    name: str, kind: DerivationKind, claimed: Decimal, fields: Mapping[str, FieldValue[Any]]
) -> bool:
    operands = (
        ("quantity", "unit_price")
        if kind is K.EXTENDED_FROM_QTY_UNIT
        else ("extended_price", "quantity")
    )
    values: list[Decimal] = []
    for operand in operands:
        field = fields[operand]
        derivation = field.derivation.kind if field.derivation is not None else K.IDENTITY
        if field.value is None or derivation in SIBLING_KINDS:
            return False
        values.append(field.value)
    if kind is K.EXTENDED_FROM_QTY_UNIT and name == "extended_price":
        return quantize_extended_price(exact_mul(values[0], values[1])) == claimed
    if kind is K.UNIT_FROM_EXTENDED and name == "unit_price" and values[1] != 0:
        return quantize_unit_price(exact_div(values[0], values[1])) == claimed
    return False


def check_field(
    name: str,
    value: FieldValue[Any],
    anchor: CellRef,
    fields: Mapping[str, FieldValue[Any]],
    index: DocumentIndex,
) -> bool:
    """Whether one non-null claim passes §5.7 steps 1-4."""
    located = _entries(name, value, anchor, index)
    if located is None:
        return False
    kind, entries = located
    claimed = value.value
    assert claimed is not None
    if kind is K.IDENTITY:
        return _identity(name, claimed, entries, index)
    if kind is K.PACK_CONVERSION:
        return _pack_conversion(name, claimed, entries, index)
    if kind is K.PRICE_BASIS:
        return _price_basis(claimed, entries, index)
    if kind is K.DISCOUNT:
        return _discount(claimed, entries, index)
    if kind is K.AMENDMENT_SET:
        return _amendment_set(name, claimed, entries)
    return _sibling(name, kind, claimed, fields)


def _resolved_evidence(value: FieldValue[Any], index: DocumentIndex) -> FieldValue[Any]:
    """An accepted claim with every `QuoteRef` turned into the `SpanRef` it resolved to."""
    if not any(isinstance(ref, QuoteRef) for ref in value.evidence):
        return value
    evidence: list[CellRef | SpanRef] = []
    for ref in value.evidence:
        if isinstance(ref, QuoteRef):
            span = index.resolve_quote(ref.doc_id, ref.quote)
            assert span is not None
            evidence.append(span)
        else:
            evidence.append(ref)
    return value.model_copy(update={"evidence": tuple(evidence)})


def downgrade(value: FieldValue[Any]) -> FieldValue[Any]:
    """A failed claim: ``CITATION_MISMATCH`` with its proposed value and evidence kept."""
    return type(value)(
        value=None,
        status="abstained",
        source=value.source,
        evidence=value.evidence,
        derivation=value.derivation,
        abstain_reason=AbstainReason.CITATION_MISMATCH,
        proposed_value=value.value,
    )


def _tier(value: FieldValue[Any]) -> frozenset[DerivationKind]:
    kind = value.derivation.kind if value.derivation is not None else K.IDENTITY
    return next(tier for tier in TIERS if kind in tier)


def verify_item(item: LineItem, index: DocumentIndex) -> LineItem:
    """Check one item's fields in topological order, with the downgrade cascade."""
    fields: dict[str, FieldValue[Any]] = {name: getattr(item, name) for name in LINE_FIELDS}
    for tier in TIERS:
        for name in LINE_FIELDS:
            value = fields[name]
            if value.value is None or _tier(value) is not tier:
                continue
            ok = check_field(name, value, item.anchor, fields, index)
            if value.source == "deterministic":
                if not ok:
                    raise VerifierInvariantError(f"deterministic {name} of {item.item_id} failed")
                continue
            fields[name] = _resolved_evidence(value, index) if ok else downgrade(value)
    return item.model_copy(update=fields)


def is_llm_item(item: LineItem) -> bool:
    return all(getattr(item, name).source == "llm" for name in LINE_FIELDS)


def hidden_item_finding(anchor: CellRef, index: DocumentIndex) -> IngestionFinding:
    sheet = index.sheets.get((anchor.doc_id, anchor.sheet))
    return IngestionFinding(
        kind="hidden_sheet" if sheet is not None and sheet.hidden else "hidden_rows",
        doc_id=anchor.doc_id,
        sheet=anchor.sheet,
        rows=(anchor.row,),
        count=1,
        detail=HIDDEN_ITEM_DETAIL,
    )


# --- Proposal checks ------------------------------------------------------------------------------


def _cue_present(op: AmendmentOp, clause: str) -> bool:
    return any(nz.token_aligned(cue, clause) for cue in OP_CUES[op])


def _target_unique(proposal: AmendmentProposal, clause: str, items: Sequence[LineItem]) -> bool:
    if proposal.target_line_no is not None:
        wanted = nz.norm(proposal.target_line_no)
        hits = [i for i in items if i.line_no is not None and nz.norm(i.line_no) == wanted]
        return nz.token_aligned(proposal.target_line_no, clause) and len(hits) == 1
    if proposal.target_sku is not None:
        wanted = nz.norm(proposal.target_sku)
        hits = [i for i in items if i.sku.value is not None and nz.norm(i.sku.value) == wanted]
        return nz.token_aligned(proposal.target_sku, clause) and len(hits) == 1
    quote = proposal.target_description_quote
    assert quote is not None
    if not nz.token_aligned(quote, clause):
        return False
    scores = sorted(
        (nz.jaccard(quote, i.description.value) for i in items if i.description.value is not None),
        reverse=True,
    )
    return (
        bool(scores)
        and scores[0] >= DESCRIPTION_TARGET_JACCARD
        and (len(scores) == 1 or scores[1] < scores[0])
    )


def _operand_parses(proposal: AmendmentProposal, spans: Sequence[str]) -> bool:
    operand = proposal.operand
    op = proposal.op
    if op is AmendmentOp.DELETE_LINE:
        return operand is None
    if op is AmendmentOp.SUBSTITUTE_ITEM:
        return isinstance(operand, str) and any(nz.token_aligned(operand, s) for s in spans)
    if not isinstance(operand, Decimal):
        return False
    if op is AmendmentOp.APPLY_DISCOUNT:
        return any(operand in nz.clause_percents(s) for s in spans)
    if op is AmendmentOp.SET_LEAD_TIME:
        return any(operand in nz.clause_lead_days(s) for s in spans)
    return any(operand in nz.clause_numbers(s) for s in spans)


def proposal_failure(
    proposal: AmendmentProposal,
    index: DocumentIndex,
    items: Sequence[LineItem],
    clauses: Sequence[SpanRef] | None = None,
) -> str | None:
    """Why a proposal fails the §5.7 proposal checks, or None if it passes.

    ``clauses`` are the requested clauses; by default every sentence of the addendum.
    """
    doc = index.texts.get(proposal.addendum_doc_id)
    if doc is None:
        return "addendum_not_found"
    allowed = tuple(clauses) if clauses is not None else doc.sentences
    containing: set[SpanRef] = set()
    spans: list[str] = []
    for ref in proposal.evidence:
        resolved = index.resolve(ref)
        if resolved is None or not isinstance(resolved.ref, SpanRef):
            return "quote_unresolved"
        span = resolved.ref
        owner = [c for c in allowed if c.start <= span.start and span.end <= c.end]
        if len(owner) != 1:
            return "quote_outside_requested_clauses"
        containing.add(owner[0])
        spans.append(resolved.text)
    if len(containing) != 1:
        return "quotes_span_several_clauses"
    clause = index.text_of(next(iter(containing)))
    if not _operand_parses(proposal, spans):
        return "operand_not_in_clause"
    if not _cue_present(proposal.op, clause):
        return "op_not_in_clause"
    if proposal.op is AmendmentOp.APPLY_DISCOUNT:
        expected = "superseding" if nz.has_superseding_cue(clause) else "cumulative"
        if proposal.discount_mode != expected:
            return "discount_mode_contradicts_clause"
    if not _target_unique(proposal, clause, items):
        return "target_not_unique"
    return None


def _check_proposal(
    proposal: AmendmentProposal, index: DocumentIndex, items: Sequence[LineItem]
) -> AmendmentProposal:
    if proposal.source != "llm" or proposal.status == "rejected":
        return proposal
    reason = proposal_failure(proposal, index, items)
    if reason is None:
        return proposal
    data = proposal.model_dump()
    data.update(status="rejected", reject_reason=reason)
    return AmendmentProposal.model_validate(data)


# --- Entry points ---------------------------------------------------------------------------------


def admit_llm_items(
    items: Sequence[LineItem], index: DocumentIndex
) -> tuple[tuple[LineItem, ...], tuple[IngestionFinding, ...]]:
    """`hybrid_verified` gate (a): verify each LLM row item; drop one anchored in hidden content.

    Returns the kept items, each checked by `verify_item`, and a hidden-content
    finding per dropped item.
    """
    kept: list[LineItem] = []
    findings: list[IngestionFinding] = []
    for item in items:
        if is_llm_item(item) and index.anchor_hidden(item.anchor):
            findings.append(hidden_item_finding(item.anchor, index))
            continue
        kept.append(verify_item(item, index))
    return tuple(kept), tuple(findings)


def verify(result: ExtractionResult, ir: DocumentIR) -> ExtractionResult:
    """Check every LLM claim and proposal of ``result`` against ``ir`` (pure, idempotent)."""
    index = DocumentIndex(ir)
    items: list[LineItem] = []
    findings = list(result.hidden_content)
    for item in result.line_items:
        if is_llm_item(item) and index.anchor_hidden(item.anchor):
            findings.append(hidden_item_finding(item.anchor, index))
            continue
        items.append(verify_item(item, index))
    proposals = tuple(_check_proposal(p, index, items) for p in result.amendments)
    return result.model_copy(
        update={
            "line_items": tuple(items),
            "amendments": proposals,
            "hidden_content": tuple(findings),
        }
    )


_LEAF_NUMBER = re.compile(r"(?<![\w.,])[$€£]?\s?(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)%?(?![\w])")


def _leaf_numbers(text: str) -> list[Decimal]:
    return [Decimal(m.group(1).replace(",", "")) for m in _LEAF_NUMBER.finditer(text)]


_LEAF_INDEX_CACHE: dict[tuple[str, str], DocumentIndex] = {}
_LEAF_INDEX_LOCK = threading.Lock()
_LEAF_INDEX_MAX = 64


def _leaf_index(doc: TextDocIR) -> DocumentIndex:
    key = (doc.doc_id, doc.byte_sha256)
    with _LEAF_INDEX_LOCK:
        cached = _LEAF_INDEX_CACHE.get(key)
    if cached is not None:
        return cached
    index = DocumentIndex(
        DocumentIR(
            package_id="leaf",
            workbook=None,
            texts=(doc,),
            findings=(),
            semantic_sha256="0" * 64,
        )
    )
    with _LEAF_INDEX_LOCK:
        if key not in _LEAF_INDEX_CACHE:
            if len(_LEAF_INDEX_CACHE) >= _LEAF_INDEX_MAX:
                _LEAF_INDEX_CACHE.pop(next(iter(_LEAF_INDEX_CACHE)))
            _LEAF_INDEX_CACHE[key] = index
        return _LEAF_INDEX_CACHE[key]


def verify_leaf(value: object, quotes: Sequence[str], doc: TextDocIR) -> bool:
    """The generic leaf rule of the external track (§5.7).

    Boolean and null leaves are not verified. Every quote must resolve uniquely
    against the document text; a string leaf passes when its normalized value
    occurs token-aligned in a resolved quote, and a number leaf when a numeric
    token of a resolved quote parses to an equal `Decimal`.
    """
    if value is None or isinstance(value, bool):
        return True
    index = _leaf_index(doc)
    spans = [index.resolve_quote(doc.doc_id, quote) for quote in quotes]
    if not spans or any(span is None for span in spans):
        return False
    texts = [doc.text[span.start : span.end] for span in spans if span is not None]
    if isinstance(value, str):
        return any(nz.token_aligned(value, text) for text in texts)
    if isinstance(value, int | float | Decimal):
        target = Decimal(str(value)) if isinstance(value, float) else Decimal(value)
        return any(number == target for text in texts for number in _leaf_numbers(text))
    return False
