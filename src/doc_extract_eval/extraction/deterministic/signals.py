"""The row signal vector of every visible row (SPEC §5.2).

Signals read only the deterministic analysis: the header mapping, the row
readings, the base reconciliation, and the deterministic amendment outcome
(which items an applied deterministic op targets, which commercial clauses
stay unconsumed). They order the gate's units by `rule_F2`; they never decide
whether a unit escalates.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from decimal import Decimal

from doc_extract_eval.domain import lexicon as nz
from doc_extract_eval.domain.a1 import parse_range
from doc_extract_eval.domain.models import DocumentIR, LineItem, RowSignals, SpanRef

from .extract import Extraction, SheetAnalysis
from .fields import LINE_FIELDS, row_text_flags
from .grammar import line_mentions, sku_mentions
from .rows import keyword_kind
from .sections import check

_READING_FLAGS = (
    "qty_parse_fail",
    "price_parse_fail",
    "lead_parse_fail",
    "uom_unrecognized",
    "pack_pattern",
    "price_basis_token",
    "arith_mismatch",
)


def _merged_rows(analysis: SheetAnalysis) -> frozenset[int]:
    rows: set[int] = set()
    for merged in analysis.sheet.merged_ranges:
        top, _, bottom, _ = parse_range(merged)
        rows.update(range(top, bottom + 1))
    return frozenset(rows)


def _mismatch_rows(analysis: SheetAnalysis) -> frozenset[int]:
    extended: dict[int, Decimal | None] = {}
    for item in analysis.items:
        extended[item.anchor.row] = item.extended_price.value
    rows: set[int] = set()
    for section in analysis.sections:
        if check(section, extended, analysis.separator)[2] == "mismatch":
            rows.update(section.rows)
    return frozenset(rows)


def _null_fields(item: LineItem) -> int:
    return sum(getattr(item, name).value is None for name in LINE_FIELDS)


def row_signals(
    extraction: Extraction,
    ir: DocumentIR,
    *,
    final: Mapping[str, LineItem],
    applied_targets: Collection[str],
    unconsumed: Collection[SpanRef],
) -> tuple[RowSignals, ...]:
    """One `RowSignals` per visible row of every visible sheet, in canonical order.

    ``final`` holds the deterministic arm's items by id; ``applied_targets`` the
    ids of items an applied deterministic op targets.
    """
    if extraction.workbook_id is None:
        return ()
    operative = [c for c in extraction.clauses if not c.header]
    unparsed = {(s.doc_id, s.start) for s in unconsumed}
    base = {item.item_id: item for item in extraction.items}
    skus = sorted({i.sku.value for i in base.values() if i.sku.value is not None})
    line_hits: dict[str, set[tuple[str, int]]] = {}
    sku_hits: dict[str, set[tuple[str, int]]] = {}
    for clause in operative:
        key = (clause.doc_id, clause.span.start)
        for line in line_mentions(clause.text):
            line_hits.setdefault(nz.norm(line), set()).add(key)
        for sku in sku_mentions(clause.text, skus):
            sku_hits.setdefault(nz.norm(sku), set()).add(key)
    out: list[RowSignals] = []
    for analysis in extraction.sheets:
        table = analysis.table
        merged = _merged_rows(analysis)
        mismatch = _mismatch_rows(analysis)
        classes = {c.row.index: c for c in analysis.rows}
        items = {item.anchor.row: item for item in analysis.items}
        for row in analysis.sheet.rows:
            if row.hidden:
                continue
            text_flags = row_text_flags(row, table if table.detected else None, analysis.separator)
            reading = analysis.readings.get(row.index)
            flags = {name: bool(reading and reading.flags.get(name)) for name in _READING_FLAGS}
            item = items.get(row.index)
            line_keys: set[tuple[str, int]] = set()
            sku_keys: set[tuple[str, int]] = set()
            if item is not None:
                if item.line_no is not None:
                    line_keys = line_hits.get(nz.norm(item.line_no), set())
                if item.sku.value is not None:
                    sku_keys = sku_hits.get(nz.norm(item.sku.value), set())
            row_class = classes.get(row.index)
            keyword = (
                row_class.keyword
                if row_class is not None
                else any(
                    c.kind == "text" and c.lexical and keyword_kind(c.lexical) is not None
                    for c in row.cells
                )
            )
            emitted = final.get(item.item_id) if item is not None else None
            out.append(
                RowSignals(
                    doc_id=extraction.workbook_id,
                    sheet=analysis.sheet.name,
                    row=row.index,
                    header_match_score=table.header_confidence,
                    table_detected=table.detected,
                    in_detected_table=table.detected and row.index > table.last_header_row,
                    multirow_header_flag=table.multirow,
                    row_in_merged_range=row.index in merged,
                    subtotal_mismatch_region=row.index in mismatch,
                    addendum_present=bool(ir.texts),
                    n_addenda=len(ir.texts),
                    addendum_mentions_sku=bool(sku_keys),
                    addendum_mentions_line=bool(line_keys),
                    addendum_op_applied=item is not None and item.item_id in applied_targets,
                    addendum_unparsed_mention=bool((line_keys | sku_keys) & unparsed),
                    summary_keyword=keyword,
                    det_emitted=item is not None,
                    det_n_null_fields=_null_fields(emitted or item) if item is not None else 0,
                    **text_flags,
                    **flags,
                )
            )
    return tuple(out)
