"""Hand-built `DocumentIR`s and LLM-sourced claims for verifier and rendering tests.

Claims built here are verifier inputs, not model output: each test states the
exact citation it checks.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from doc_extract_eval.domain.a1 import parse_cell
from doc_extract_eval.domain.canonical import sha256_hex
from doc_extract_eval.domain.enums import AbstainReason, DerivationKind
from doc_extract_eval.domain.models import (
    CellIR,
    CellRef,
    Derivation,
    DocumentIR,
    EvidenceRef,
    ExtractionResult,
    LineItem,
    QuoteRef,
    RowIR,
    SheetIR,
    SpanRef,
    TextDocIR,
    WorkbookIR,
    item_id_for,
)
from doc_extract_eval.domain.semantic import build_document_ir
from doc_extract_eval.domain.text import segment_sentences

WB = "quote.xlsx"
FIELDS = (
    "sku",
    "description",
    "quantity",
    "uom",
    "unit_price",
    "extended_price",
    "currency",
    "lead_time_days",
)


def cell(
    ref: str,
    lexical: str | None,
    *,
    kind: str | None = None,
    fmt: str | None = None,
    comment: str | None = None,
    formula: str | None = None,
) -> CellIR:
    row, col = parse_cell(ref)
    if kind is None:
        try:
            Decimal(lexical or "x")
            kind = "number"
        except ArithmeticError:
            kind = "text"
    state = "none" if formula is None else ("uncached" if lexical is None else "cached")
    return CellIR(
        ref=ref,
        row=row,
        col=col,
        kind=kind,  # type: ignore[arg-type]
        lexical=lexical,
        formula=formula,
        formula_state=state,  # type: ignore[arg-type]
        num_fmt_id=None,
        format_code=fmt,
        comment=comment,
    )


def row(index: int, *cells: CellIR, hidden: bool = False) -> RowIR:
    return RowIR(index=index, hidden=hidden, cells=cells)


def sheet(
    name: str, *rows: RowIR, position: int = 0, state: str = "visible", merged: tuple[str, ...] = ()
) -> SheetIR:
    return SheetIR(
        name=name,
        position=position,
        state=state,  # type: ignore[arg-type]
        declared_dimension=None,
        observed_extent=None,
        merged_ranges=merged,
        rows=rows,
        styled_empty_cells=0,
    )


def text_doc(doc_id: str, text: str) -> TextDocIR:
    return TextDocIR(
        doc_id=doc_id,
        media_type="text/plain",
        text=text,
        sentences=segment_sentences(doc_id, text),
        page_offsets=None,
        byte_sha256=sha256_hex(text.encode("utf-8")),
    )


def package(*sheets: SheetIR, texts: tuple[TextDocIR, ...] = ()) -> DocumentIR:
    workbook = WorkbookIR(
        doc_id=WB, date1904=False, sheets=sheets, byte_sha256=sha256_hex(b"workbook fixture")
    )
    return build_document_ir("fixture", workbook, texts)


def ref(cell_ref: str, sheet_name: str = "Quote") -> CellRef:
    return CellRef(doc_id=WB, sheet=sheet_name, cell=cell_ref)


def quote(doc_id: str, text: str) -> QuoteRef:
    return QuoteRef(doc_id=doc_id, quote=text)


def claim(
    value: Any,
    *evidence: EvidenceRef,
    derivation: DerivationKind | None = None,
    roles: tuple[str, ...] = (),
) -> dict[str, Any]:
    """`FieldValue` data of one LLM claim."""
    return {
        "value": value,
        "status": "extracted" if derivation in (None, DerivationKind.IDENTITY) else "derived",
        "source": "llm",
        "evidence": evidence,
        "derivation": None if derivation is None else Derivation(kind=derivation, roles=roles),  # type: ignore[arg-type]
        "abstain_reason": None,
        "proposed_value": None,
    }


def abstained(reason: AbstainReason = AbstainReason.NOT_IN_SOURCE) -> dict[str, Any]:
    return {
        "value": None,
        "status": "abstained",
        "source": "llm",
        "evidence": (),
        "derivation": None,
        "abstain_reason": reason,
        "proposed_value": None,
    }


def item(
    anchor: CellRef, fields: Mapping[str, dict[str, Any]], line_no: str | None = None
) -> LineItem:
    data = {name: fields.get(name, abstained()) for name in FIELDS}
    return LineItem.model_validate(
        {
            "item_id": item_id_for(anchor),
            "anchor": anchor,
            "line_no": line_no,
            "amendments_applied": (),
            **data,
        }
    )


def result(*items: LineItem) -> ExtractionResult:
    return ExtractionResult(
        line_items=items,
        amendments=(),
        unconsumed_clauses=(),
        hidden_content=(),
        reconciliation=(),
        det_llm_disagreements=(),
        escalation_units=(),
        dropped_unrequested_items=0,
        row_signals=(),
    )


def span(doc: TextDocIR, text: str) -> SpanRef:
    start = doc.text.index(text)
    return SpanRef(doc_id=doc.doc_id, start=start, end=start + len(text))
