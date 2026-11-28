"""`extract`: the deterministic reading of one package (SPEC §5.2).

Per visible sheet: the decimal separator, the header mapping, the row classes,
and one base `LineItem` per item row of a detected table. Per addendum: the
header, the classified sentences, and the parsed ops. Amendment application,
the gate, and assembly live one layer up, in `doc_extract_eval.extraction`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from doc_extract_eval.domain import lexicon as nz
from doc_extract_eval.domain.models import CellRef, DocumentIR, LineItem, SheetIR, item_id_for

from .fields import RowInputs, RowReading, read_item
from .grammar import Clause, Header, ParsedOp, clauses, parse_header, parse_op
from .headers import Table, find_table
from .rows import RowClass, classify_rows
from .sections import Section, sections


@dataclass(frozen=True)
class SheetAnalysis:
    sheet: SheetIR
    separator: nz.DecimalSeparator
    table: Table
    rows: tuple[RowClass, ...]  # empty when no table is detected
    readings: Mapping[int, RowReading]  # item row index -> its reading
    items: tuple[LineItem, ...]
    sections: tuple[Section, ...]

    @property
    def detected(self) -> bool:
        return self.table.detected


@dataclass(frozen=True)
class Extraction:
    """The deterministic reading of one package, before amendments."""

    workbook_id: str | None
    sheets: tuple[SheetAnalysis, ...]  # visible sheets, in workbook order
    headers: Mapping[str, Header]  # by addendum doc_id
    clauses: tuple[Clause, ...]  # every addendum sentence, in document order
    ops: tuple[ParsedOp, ...]

    @property
    def items(self) -> tuple[LineItem, ...]:
        return tuple(item for sheet in self.sheets for item in sheet.items)

    def sheet(self, name: str) -> SheetAnalysis | None:
        return next((s for s in self.sheets if s.sheet.name == name), None)


def separator_of(sheet: SheetIR) -> nz.DecimalSeparator:
    """The sheet's decimal separator, voted over all its text cells (as the verifier reads it)."""
    return nz.detect_separator(
        cell.lexical
        for row in sheet.rows
        for cell in row.cells
        if cell.kind == "text" and cell.lexical is not None
    )


def _item(
    doc_id: str, sheet: SheetIR, table: Table, row_index: int, reading: RowReading
) -> LineItem:
    desc_col = table.columns["description"]
    anchor_cell = next(
        c for r in sheet.rows if r.index == row_index for c in r.cells if c.col == desc_col
    )
    anchor = CellRef(doc_id=doc_id, sheet=sheet.name, cell=anchor_cell.ref)
    data: dict[str, Any] = {
        "item_id": item_id_for(anchor),
        "anchor": anchor,
        "line_no": reading.line_no,
        **reading.fields,
        "amendments_applied": (),
    }
    return LineItem.model_validate(data)


def _analyse(doc_id: str, sheet: SheetIR, floor: Decimal) -> SheetAnalysis:
    separator = separator_of(sheet)
    table = find_table(sheet, separator, floor)
    if not table.detected or "description" not in table.columns:
        return SheetAnalysis(sheet, separator, table, (), {}, (), ())
    classes = classify_rows(table, separator)
    readings: dict[int, RowReading] = {}
    items: list[LineItem] = []
    ambiguous = False
    for row_class in classes:
        if row_class.kind == "note":
            ambiguous = True
            continue
        if row_class.kind != "item":
            ambiguous = False
            continue
        inputs = RowInputs(doc_id=doc_id, table=table, separator=separator, uom_ambiguous=ambiguous)
        reading = read_item(row_class.row, inputs)
        readings[row_class.row.index] = reading
        items.append(_item(doc_id, sheet, table, row_class.row.index, reading))
    return SheetAnalysis(
        sheet, separator, table, classes, readings, tuple(items), sections(classes)
    )


def extract(ir: DocumentIR, *, header_confidence_floor: Decimal) -> Extraction:
    """Read every visible sheet and every addendum of ``ir``; hidden content is never read."""
    workbook = ir.workbook
    analyses: list[SheetAnalysis] = []
    if workbook is not None:
        for sheet in workbook.sheets:
            if not sheet.hidden:
                analyses.append(_analyse(workbook.doc_id, sheet, header_confidence_floor))
    headers: dict[str, Header] = {}
    all_clauses: list[Clause] = []
    ops: list[ParsedOp] = []
    for doc in ir.texts:
        header = parse_header(doc)
        headers[doc.doc_id] = header
        for clause in clauses(doc, header):
            all_clauses.append(clause)
            if not clause.header and (parsed := parse_op(clause, header)) is not None:
                ops.append(parsed)
    return Extraction(
        workbook_id=None if workbook is None else workbook.doc_id,
        sheets=tuple(analyses),
        headers=headers,
        clauses=tuple(all_clauses),
        ops=tuple(ops),
    )
