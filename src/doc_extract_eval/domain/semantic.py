"""The pinned semantic-hash projection of a `DocumentIR` (SPEC §4.4).

The projection keeps what a package *says* and drops how its bytes happen to
be laid out. Changing it changes every manifest hash, so it needs a new ADR
(ADR-002 §4).

Included: for the workbook, ``doc_id``, ``date1904``, and the sheets (name,
position, state, merged ranges), their rows (index, hidden), and their cells
(ref, kind, ``lexical``, formula, formula state, format code, comment); for each
text document, ``doc_id``, ``media_type``, the normalized text, and
``page_offsets``. Excluded: ``package_id``, ``num_fmt_id``, declared and
observed dimensions, ``styled_empty_cells``, sentence spans, findings, and byte
SHA-256s.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal

from .a1 import parse_range, range_ref
from .canonical import canonical_sha256, decimal_str
from .models import CellIR, DocumentIR, IngestionFinding, SheetIR, TextDocIR, WorkbookIR

# ECMA-376 Part 1 §18.8.30: the built-in number formats defined for all locales.
# IDs not listed here (5-8, 23-36, 41-44, 50+) have no fixed code and map to None.
BUILTIN_FORMAT_CODES: Mapping[int, str] = {
    0: "General",
    1: "0",
    2: "0.00",
    3: "#,##0",
    4: "#,##0.00",
    9: "0%",
    10: "0.00%",
    11: "0.00E+00",
    12: "# ?/?",
    13: "# ??/??",
    14: "mm-dd-yy",
    15: "d-mmm-yy",
    16: "d-mmm",
    17: "mmm-yy",
    18: "h:mm AM/PM",
    19: "h:mm:ss AM/PM",
    20: "h:mm",
    21: "h:mm:ss",
    22: "m/d/yy h:mm",
    37: "#,##0 ;(#,##0)",
    38: "#,##0 ;[Red](#,##0)",
    39: "#,##0.00;(#,##0.00)",
    40: "#,##0.00;[Red](#,##0.00)",
    45: "mm:ss",
    46: "[h]:mm:ss",
    47: "mmss.0",
    48: "##0.0E+0",
    49: "@",
}

# styled_empty_bloat is reported when a sheet carries at least this many styled
# empty cells and more of them than non-empty cells.
STYLED_EMPTY_BLOAT_MIN = 1_000


def resolve_format_code(num_fmt_id: int | None, custom_codes: Mapping[int, str]) -> str | None:
    """A cell's format code: a custom ``numFmt`` entry wins, else the built-in table, else None."""
    if num_fmt_id is None:
        return None
    if num_fmt_id in custom_codes:
        return custom_codes[num_fmt_id]
    return BUILTIN_FORMAT_CODES.get(num_fmt_id)


def canonical_lexical(cell: CellIR) -> str | None:
    """The hashed form of a cell's lexical value (SPEC §4.4)."""
    if cell.formula_state == "uncached" or cell.lexical is None:
        return None
    if cell.kind == "number":
        return decimal_str(Decimal(cell.lexical.strip()))
    if cell.kind == "bool":
        return "TRUE" if cell.lexical.upper() in {"1", "TRUE"} else "FALSE"
    return cell.lexical


def _project_sheet(sheet: SheetIR) -> dict[str, object]:
    merged = sorted(parse_range(ref) for ref in sheet.merged_ranges)
    return {
        "name": sheet.name,
        "position": sheet.position,
        "state": sheet.state,
        "merged_ranges": [range_ref(*bounds) for bounds in merged],
        "rows": [
            {
                "index": row.index,
                "hidden": row.hidden,
                "cells": [
                    {
                        "ref": cell.ref,
                        "kind": cell.kind,
                        "lexical": canonical_lexical(cell),
                        "formula": cell.formula,
                        "formula_state": cell.formula_state,
                        "format_code": cell.format_code,
                        "comment": cell.comment,
                    }
                    for cell in sorted(row.cells, key=lambda c: c.col)
                ],
            }
            for row in sorted(sheet.rows, key=lambda r: r.index)
        ],
    }


def semantic_projection(
    workbook: WorkbookIR | None, texts: Iterable[TextDocIR]
) -> dict[str, object]:
    """The canonical data that :func:`semantic_sha256` hashes."""
    return {
        "workbook": None
        if workbook is None
        else {
            "doc_id": workbook.doc_id,
            "date1904": workbook.date1904,
            "sheets": [
                _project_sheet(sheet) for sheet in sorted(workbook.sheets, key=lambda s: s.position)
            ],
        },
        "texts": [
            {
                "doc_id": text.doc_id,
                "media_type": text.media_type,
                "text": text.text,
                "page_offsets": None if text.page_offsets is None else list(text.page_offsets),
            }
            for text in sorted(texts, key=lambda t: t.doc_id)
        ],
    }


def semantic_sha256_of(workbook: WorkbookIR | None, texts: Iterable[TextDocIR]) -> str:
    return canonical_sha256(semantic_projection(workbook, texts))


def semantic_sha256(ir: DocumentIR) -> str:
    """Recompute a package's semantic hash from its content (the stored field is ignored)."""
    return semantic_sha256_of(ir.workbook, ir.texts)


def workbook_findings(workbook: WorkbookIR) -> tuple[IngestionFinding, ...]:
    """Every finding a workbook's IR implies, in sheet order (SPEC §2 finding kinds)."""
    findings: list[IngestionFinding] = []
    doc = workbook.doc_id
    for sheet in sorted(workbook.sheets, key=lambda s: s.position):
        cells = [cell for row in sheet.rows for cell in row.cells]
        if sheet.declared_dimension is not None and sheet.declared_dimension != (
            sheet.observed_extent
        ):
            findings.append(
                IngestionFinding(
                    kind="dimension_mismatch",
                    doc_id=doc,
                    sheet=sheet.name,
                    detail=f"declared {sheet.declared_dimension}, observed {sheet.observed_extent}",
                )
            )
        if sheet.state != "visible":
            findings.append(
                IngestionFinding(
                    kind="hidden_sheet",
                    doc_id=doc,
                    sheet=sheet.name,
                    count=len(sheet.rows),
                    detail=sheet.state,
                )
            )
        hidden_rows = tuple(row.index for row in sheet.rows if row.hidden)
        if hidden_rows:
            findings.append(
                IngestionFinding(
                    kind="hidden_rows",
                    doc_id=doc,
                    sheet=sheet.name,
                    rows=hidden_rows,
                    count=len(hidden_rows),
                )
            )
        commented = tuple(cell.ref for cell in cells if cell.comment is not None)
        if commented:
            findings.append(
                IngestionFinding(
                    kind="comments_present",
                    doc_id=doc,
                    sheet=sheet.name,
                    cells=commented,
                    count=len(commented),
                )
            )
        uncached = tuple(cell.ref for cell in cells if cell.formula_state == "uncached")
        if uncached:
            findings.append(
                IngestionFinding(
                    kind="uncached_formulas",
                    doc_id=doc,
                    sheet=sheet.name,
                    cells=uncached,
                    count=len(uncached),
                )
            )
        if sheet.styled_empty_cells >= STYLED_EMPTY_BLOAT_MIN and sheet.styled_empty_cells > len(
            cells
        ):
            findings.append(
                IngestionFinding(
                    kind="styled_empty_bloat",
                    doc_id=doc,
                    sheet=sheet.name,
                    count=sheet.styled_empty_cells,
                )
            )
    return tuple(findings)


def observed_extent(rows: Sequence[tuple[int, Sequence[int]]]) -> str | None:
    """Bounding A1 range of non-empty cells given (row index, columns) pairs; None if empty."""
    cells = [(index, col) for index, cols in rows for col in cols]
    if not cells:
        return None
    return range_ref(
        min(r for r, _ in cells),
        min(c for _, c in cells),
        max(r for r, _ in cells),
        max(c for _, c in cells),
    )


def build_document_ir(
    package_id: str,
    workbook: WorkbookIR | None,
    texts: Iterable[TextDocIR],
    findings: Iterable[IngestionFinding] = (),
) -> DocumentIR:
    """Assemble a `DocumentIR` with texts in ``doc_id`` order and its semantic hash filled in.

    Workbook findings implied by the IR are computed here; ``findings`` adds any
    others (for example from ingestion).
    """
    ordered = tuple(sorted(texts, key=lambda t: t.doc_id))
    implied = workbook_findings(workbook) if workbook is not None else ()
    return DocumentIR(
        package_id=package_id,
        workbook=workbook,
        texts=ordered,
        findings=(*implied, *findings),
        semantic_sha256=semantic_sha256_of(workbook, ordered),
    )
