"""The in-memory semantic package model (SPEC §6.1).

The model *is* the generator-built `DocumentIR` content: a `WorkbookIR` and
the `TextDocIR`s, plus the few byte-layout hints the writer needs (which
uncached formulas carry an empty ``<v></v>``, and how many unused ``cellXfs``
to emit). The writer, the gold, and the `DocumentIR` all derive from it, so
they cannot disagree.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from doc_extract_eval.domain.a1 import cell_ref
from doc_extract_eval.domain.canonical import decimal_str, sha256_hex
from doc_extract_eval.domain.models import CellIR, DocumentIR, RowIR, SheetIR, TextDocIR, WorkbookIR
from doc_extract_eval.domain.semantic import build_document_ir, observed_extent
from doc_extract_eval.domain.text import normalize_text, segment_sentences

PLACEHOLDER_SHA = "0" * 64


@dataclass(frozen=True)
class NumberFormat:
    num_fmt_id: int
    code: str

    @property
    def custom(self) -> bool:
        return self.num_fmt_id >= 164


GENERAL = NumberFormat(0, "General")
INTEGER = NumberFormat(1, "0")
TWO_DP = NumberFormat(4, "#,##0.00")
USD_FORMAT = NumberFormat(164, '"$"#,##0.00')
GBP_FORMAT = NumberFormat(165, "[$£-809]#,##0.00")
CAD_FORMAT = NumberFormat(166, '"C$"#,##0.00')


def text_cell(row: int, col: int, text: str, comment: str | None = None) -> CellIR:
    return CellIR(
        ref=cell_ref(row, col),
        row=row,
        col=col,
        kind="text",
        lexical=text,
        formula=None,
        formula_state="none",
        num_fmt_id=GENERAL.num_fmt_id,
        format_code=GENERAL.code,
        comment=comment,
    )


def number_cell(
    row: int,
    col: int,
    value: Decimal | int,
    fmt: NumberFormat = GENERAL,
    comment: str | None = None,
) -> CellIR:
    return CellIR(
        ref=cell_ref(row, col),
        row=row,
        col=col,
        kind="number",
        lexical=decimal_str(Decimal(value)),
        formula=None,
        formula_state="none",
        num_fmt_id=fmt.num_fmt_id,
        format_code=fmt.code,
        comment=comment,
    )


def formula_cell(
    row: int, col: int, formula: str, cached: Decimal | None, fmt: NumberFormat = GENERAL
) -> CellIR:
    return CellIR(
        ref=cell_ref(row, col),
        row=row,
        col=col,
        kind="number",
        lexical=None if cached is None else decimal_str(cached),
        formula=formula,
        formula_state="uncached" if cached is None else "cached",
        num_fmt_id=fmt.num_fmt_id,
        format_code=fmt.code,
        comment=None,
    )


@dataclass
class SheetDraft:
    """A mutable sheet under construction; cells are keyed by (row, col)."""

    name: str
    state: str = "visible"
    cells: dict[tuple[int, int], CellIR] = field(default_factory=dict)
    hidden_rows: set[int] = field(default_factory=set)
    merged: list[str] = field(default_factory=list)
    styled_empty_cells: int = 0
    declared_dimension: str | None = None  # None: write the observed extent

    def put(self, cell: CellIR) -> CellIR:
        key = (cell.row, cell.col)
        if key in self.cells:
            raise ValueError(f"{self.name}!{cell.ref} written twice")
        self.cells[key] = cell
        return cell

    def comment(self, row: int, col: int, text: str) -> CellIR:
        cell = self.cells[(row, col)]
        if cell.comment is not None:
            raise ValueError(f"{self.name}!{cell.ref} already has a comment")
        updated = cell.model_copy(update={"comment": text})
        self.cells[(row, col)] = updated
        return updated

    @property
    def last_row(self) -> int:
        return max((row for row, _ in self.cells), default=0)

    def freeze(self, position: int) -> SheetIR:
        by_row: dict[int, list[CellIR]] = {}
        for (row, _), cell in sorted(self.cells.items()):
            by_row.setdefault(row, []).append(cell)
        rows = tuple(
            RowIR(index=index, hidden=index in self.hidden_rows, cells=tuple(cells))
            for index, cells in sorted(by_row.items())
        )
        extent = observed_extent([(row.index, [cell.col for cell in row.cells]) for row in rows])
        return SheetIR(
            name=self.name,
            position=position,
            state=self.state,  # type: ignore[arg-type]
            declared_dimension=self.declared_dimension or extent,
            observed_extent=extent,
            merged_ranges=tuple(self.merged),
            rows=rows,
            styled_empty_cells=self.styled_empty_cells,
        )


def make_workbook(doc_id: str, sheets: Sequence[SheetDraft]) -> WorkbookIR:
    return WorkbookIR(
        doc_id=doc_id,
        date1904=False,
        sheets=tuple(sheet.freeze(position) for position, sheet in enumerate(sheets)),
        byte_sha256=PLACEHOLDER_SHA,
    )


def make_text(doc_id: str, text: str) -> TextDocIR:
    normalized = normalize_text(text)
    return TextDocIR(
        doc_id=doc_id,
        media_type="text/markdown" if doc_id.endswith(".md") else "text/plain",
        text=normalized,
        sentences=segment_sentences(doc_id, normalized),
        page_offsets=None,
        byte_sha256=sha256_hex(normalized.encode("utf-8")),
    )


@dataclass(frozen=True)
class PackageModel:
    """One package: its content plus writer hints. ``workbook.byte_sha256`` is a placeholder."""

    package_id: str
    workbook: WorkbookIR
    texts: tuple[TextDocIR, ...]
    empty_v: frozenset[tuple[str, str]] = frozenset()  # (sheet, ref) written as <v></v>
    extra_xfs: int = 0

    def text_bytes(self) -> dict[str, bytes]:
        return {text.doc_id: text.text.encode("utf-8") for text in self.texts}

    def document_ir(self, workbook_bytes: bytes) -> DocumentIR:
        workbook = self.workbook.model_copy(update={"byte_sha256": sha256_hex(workbook_bytes)})
        return build_document_ir(self.package_id, workbook, self.texts)

    def replace(self, **changes: object) -> PackageModel:
        values = {
            "package_id": self.package_id,
            "workbook": self.workbook,
            "texts": self.texts,
            "empty_v": self.empty_v,
            "extra_xfs": self.extra_xfs,
        }
        values.update(changes)
        return PackageModel(**values)  # type: ignore[arg-type]


def sheet_draft(sheet: SheetIR) -> SheetDraft:
    """Reopen a frozen sheet for appending (twins add payloads after the last row)."""
    draft = SheetDraft(
        name=sheet.name,
        state=sheet.state,
        merged=list(sheet.merged_ranges),
        styled_empty_cells=sheet.styled_empty_cells,
        declared_dimension=None
        if sheet.declared_dimension == sheet.observed_extent
        else sheet.declared_dimension,
    )
    for row in sheet.rows:
        if row.hidden:
            draft.hidden_rows.add(row.index)
        for cell in row.cells:
            draft.put(cell)
    return draft


def all_cells(sheets: Iterable[SheetIR]) -> Iterable[tuple[SheetIR, CellIR]]:
    for sheet in sheets:
        for row in sheet.rows:
            for cell in row.cells:
                yield sheet, cell
