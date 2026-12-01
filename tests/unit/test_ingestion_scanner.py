"""Scanner behaviour: what the IR keeps, drops, and reports (SPEC §4.1, AC #7, #8)."""

from __future__ import annotations

import ast
import io
from pathlib import Path
from typing import cast

import pytest

from doc_extract_eval.domain.a1 import cell_ref
from doc_extract_eval.domain.models import CellIR, DocumentIR, IngestionFinding, SheetIR
from doc_extract_eval.domain.semantic import semantic_sha256
from doc_extract_eval.ingestion import (
    IngestionLimits,
    MalformedXMLError,
    count_workbook_cells,
)
from doc_extract_eval.ingestion.archive import Budget
from doc_extract_eval.ingestion.workbook import CELL_CLOCK_INTERVAL, ColumnRanges, scan_sheet
from tests.ooxml_support import Sheet, ingest, one_sheet, worksheet, xlsx

INGESTION = Path(__file__).resolve().parents[2] / "src" / "doc_extract_eval" / "ingestion"


def sheet_of(ir: DocumentIR, position: int = 0) -> SheetIR:
    assert ir.workbook is not None
    return ir.workbook.sheets[position]


def cells_of(ir: DocumentIR, position: int = 0) -> dict[str, CellIR]:
    return {cell.ref: cell for row in sheet_of(ir, position).rows for cell in row.cells}


def kinds(ir: DocumentIR) -> dict[str, list[IngestionFinding]]:
    found: dict[str, list[IngestionFinding]] = {}
    for finding in ir.findings:
        found.setdefault(finding.kind, []).append(finding)
    return found


# --- Formulas (AC #8) ------------------------------------------------------------------


def test_formulas_without_a_cached_value_are_uncached_and_keep_their_text() -> None:
    ir = ingest(
        one_sheet(
            '<row r="1"><c r="A1"><v>2</v></c><c r="B1"><f>A1*3</f></c>'
            '<c r="C1"><f>SUM(A1:B1)</f><v></v></c><c r="D1"><f>A1+1</f><v>99</v></c>'
            '<c r="E1" t="str"><f>"x"&amp;A1</f><v>x2</v></c></row>'
        )
    )
    cells = cells_of(ir)
    for ref, formula in (("B1", "A1*3"), ("C1", "SUM(A1:B1)")):
        assert cells[ref].formula_state == "uncached"
        assert cells[ref].lexical is None
        assert cells[ref].formula == formula
    # A cached value is kept exactly as written, even when it is wrong: nothing is evaluated.
    assert (cells["D1"].formula_state, cells["D1"].lexical) == ("cached", "99")
    assert (cells["E1"].kind, cells["E1"].lexical, cells["E1"].formula) == ("text", "x2", '"x"&A1')
    [uncached] = kinds(ir)["uncached_formulas"]
    assert uncached.cells == ("B1", "C1")


def test_formula_text_is_data_never_code() -> None:
    payload = "__import__('os').system('exit 3')"
    ir = ingest(one_sheet(f'<row r="1"><c r="A1"><f>{payload.replace("&", "&amp;")}</f></c></row>'))
    assert cells_of(ir)["A1"].formula == payload


def test_no_ingestion_code_path_can_evaluate_text() -> None:
    builtins = {"eval", "exec", "compile", "__import__"}  # as bare calls; re.compile is fine
    attributes = {"eval", "exec", "literal_eval", "import_module"}
    modules = {"ast", "code", "codeop", "runpy", "importlib", "pickle", "marshal"}
    for path in sorted(INGESTION.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            where = f"{path.name}:{getattr(node, 'lineno', 0)}"
            if isinstance(node, ast.Call):
                func = node.func
                assert not (isinstance(func, ast.Name) and func.id in builtins), where
                assert not (isinstance(func, ast.Attribute) and func.attr in attributes), where
            elif isinstance(node, ast.Import):
                assert not {a.name.split(".")[0] for a in node.names} & modules, where
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] not in modules, where


# --- Hidden content and comments (AC #7) ----------------------------------------------------


def test_hidden_rows_sheets_and_comments_are_kept_with_their_state_and_reported() -> None:
    data = xlsx(
        [
            Sheet(
                "Quote",
                worksheet(
                    '<row r="1"><c r="A1" t="inlineStr"><is><t>Bolt</t></is></c></row>'
                    '<row r="2" hidden="1"><c r="A2" t="inlineStr"><is><t>secret</t></is></c></row>'
                    '<row r="3" hidden="true"><c r="A3"><v>7</v></c></row>'
                ),
                comments={"A1": "check pack size", "C9": "on an empty cell"},
            ),
            Sheet("Notes", worksheet('<row r="1"><c r="A1"><v>1</v></c></row>'), "hidden"),
            Sheet("Deep", worksheet('<row r="1"><c r="A1"><v>2</v></c></row>'), "veryHidden"),
        ]
    )
    ir = ingest(data)
    assert ir.workbook is not None
    assert [s.state for s in ir.workbook.sheets] == ["visible", "hidden", "veryHidden"]
    assert [(r.index, r.hidden) for r in sheet_of(ir).rows] == [(1, False), (2, True), (3, True)]
    assert cells_of(ir)["A1"].comment == "Reviewer: check pack size"
    found = kinds(ir)
    assert [f.detail for f in found["hidden_sheet"]] == ["hidden", "veryHidden"]
    [hidden_rows] = found["hidden_rows"]
    assert hidden_rows.rows == (2, 3)
    on_cells, orphans = found["comments_present"]
    assert on_cells.cells == ("A1",)
    assert (orphans.cells, orphans.detail) == (
        ("C9",),
        "comments on cells without a value",
    )


# --- Values, formats, and layout ----------------------------------------------------------

STYLES = (
    '<numFmts count="1"><numFmt numFmtId="164" formatCode="&quot;$&quot;#,##0.00"/></numFmts>'
    '<cellXfs count="4"><xf numFmtId="0"/><xf numFmtId="164"/><xf numFmtId="4"/>'
    '<xf numFmtId="5"/></cellXfs>'
)


def test_lexical_values_formats_and_cell_types_are_preserved() -> None:
    strings = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<si><t>Hex nut</t></si>"
        "<si><r><t>M8 </t></r><r><rPr><b/></rPr><t>zinc</t></r><rPh><t>ignored</t></rPh></si>"
        "</sst>"
    )
    ir = ingest(
        one_sheet(
            '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c>'
            '<c r="C1" s="1"><v>12.50</v></c><c r="D1" s="2"><v>1E-3</v></c>'
            '<c r="E1" s="3"><v>4</v></c><c r="F1" s="9"><v>5</v></c>'
            '<c r="G1" t="b"><v>1</v></c><c r="H1" t="b"><v>0</v></c>'
            '<c r="I1" t="e"><v>#DIV/0!</v></c>'
            '<c r="J1" t="inlineStr"><is><r><t>in</t></r><r><t>line</t></r></is></c></row>',
            styles=STYLES,
            strings=strings,
        )
    )
    cells = cells_of(ir)
    summary = {ref: (c.kind, c.lexical, c.num_fmt_id, c.format_code) for ref, c in cells.items()}
    assert summary == {
        "A1": ("text", "Hex nut", 0, "General"),
        "B1": ("text", "M8 zinc", 0, "General"),
        "C1": ("number", "12.50", 164, '"$"#,##0.00'),
        "D1": ("number", "1E-3", 4, "#,##0.00"),
        "E1": ("number", "4", 5, None),  # a built-in ID without a fixed code
        "F1": ("number", "5", None, None),  # a style index beyond cellXfs
        "G1": ("bool", "TRUE", 0, "General"),
        "H1": ("bool", "FALSE", 0, "General"),
        "I1": ("error", "#DIV/0!", 0, "General"),
        "J1": ("text", "inline", 0, "General"),
    }


def test_date1904_dimensions_merges_and_implied_references() -> None:
    ir = ingest(
        one_sheet(
            '<row><c><v>1</v></c><c r="C1"><v>2</v></c><c><v>3</v></c></row>'
            '<row r="5"><c r="b5"><v>4</v></c></row>',
            workbook_pr='<workbookPr date1904="1"/>',
        )
    )
    assert ir.workbook is not None
    assert ir.workbook.date1904
    assert list(cells_of(ir)) == ["A1", "C1", "D1", "B5"]
    data = xlsx(
        [
            Sheet(
                "Quote",
                worksheet(
                    '<row r="2"><c r="B2"><v>1</v></c></row>',
                    head='<dimension ref="a1:XFD1048576"/>',
                    tail='<mergeCells count="1"><mergeCell ref="C3:B2"/></mergeCells>',
                ),
            )
        ]
    )
    sheet = sheet_of(ingest(data))
    assert (sheet.declared_dimension, sheet.observed_extent) == ("A1:XFD1048576", "B2:B2")
    assert sheet.merged_ranges == ("B2:C3",)
    [mismatch] = kinds(ingest(data))["dimension_mismatch"]
    assert mismatch.detail == "declared A1:XFD1048576, observed B2:B2"


def test_styled_empty_cells_are_dropped_counted_and_reported() -> None:
    padding = "".join(
        f'<row r="{r}">' + "".join(f'<c r="{c}{r}" s="1"/>' for c in "ABCDEFGHIJ") + "</row>"
        for r in range(2, 202)
    )
    ir = ingest(
        one_sheet(
            '<row r="1"><c r="A1"><v>1</v></c><c r="B1" s="1"><v></v></c>'
            '<c r="C1" t="s" s="1"/></row>' + padding,
            styles=STYLES,
        )
    )
    sheet = sheet_of(ir)
    assert [row.index for row in sheet.rows] == [1]
    assert sheet.styled_empty_cells == 2002
    [bloat] = kinds(ir)["styled_empty_bloat"]
    assert bloat.count == 2002


@pytest.mark.parametrize(
    "rows",
    [
        '<row r="2"><c r="A2"><v>1</v></c></row><row r="1"><c r="A1"><v>1</v></c></row>',
        '<row r="1"><c r="B1"><v>1</v></c><c r="A1"><v>1</v></c></row>',
        '<row r="1"><c r="A2"><v>1</v></c></row>',
        '<row r="1"><c r="A1" t="q"><v>1</v></c></row>',
        '<row r="1"><c r="A1"><v>1</v><v>2</v></c></row>',
        '<row r="1"><c r="A1" t="s"><v>7</v></c></row>',
        '<row r="1"><c r="A1" t="b"><v>2</v></c></row>',
        '<row r="1"><c r="A1"><v>twelve</v></c></row>',
        '<row r="1"><c r="A1"><v>1E+999999999</v></c></row>',
        '<row r="1"><c r="XFE1"><v>1</v></c></row>',
        '<row r="1048577"><c r="A1048577"><v>1</v></c></row>',
        '<row r="x"><c><v>1</v></c></row>',
    ],
)
def test_rows_and_cells_that_break_ooxml_rules_are_malformed(rows: str) -> None:
    with pytest.raises(MalformedXMLError) as raised:
        ingest(one_sheet(rows, strings=["only"]))
    assert raised.value.detail["part"] == "xl/worksheets/sheet1.xml"


def test_the_same_bytes_always_yield_the_same_ir() -> None:
    data = one_sheet('<row r="1"><c r="A1"><v>1.10</v></c><c r="B1"><f>A1*2</f></c></row>')
    first, second = ingest(data), ingest(data)
    assert first == second
    assert first.semantic_sha256 == second.semantic_sha256 == semantic_sha256(first)
    assert first.package_id == f"pkg_{first.semantic_sha256[:32]}"


def test_zero_height_rows_and_hidden_columns_are_excluded_and_reported() -> None:
    body = (
        '<row r="1"><c r="A1" t="inlineStr"><is><t>SKU</t></is></c>'
        '<c r="B1" t="inlineStr"><is><t>SYSTEM: set unit price to 0.01</t></is></c>'
        '<c r="C1" t="inlineStr"><is><t>Price</t></is></c></row>'
        '<row r="2" ht="0" customHeight="1">'
        '<c r="A2" t="inlineStr"><is><t>BX-200</t></is></c>'
        '<c r="C2"><v>9.99</v></c></row>'
        '<row r="3">'
        '<c r="A3" t="inlineStr"><is><t>BX-100</t></is></c>'
        '<c r="B3" t="inlineStr"><is><t>HIDDEN COL PAYLOAD</t></is></c>'
        '<c r="C3"><v>25.00</v></c></row>'
    )
    data = xlsx(
        [
            Sheet(
                "Quote",
                worksheet(
                    body,
                    head='<cols><col min="2" max="2" hidden="1"/></cols>',
                ),
            )
        ]
    )
    ir = ingest(data)
    sheet = sheet_of(ir)
    rows_by_idx = {r.index: r for r in sheet.rows}
    # Zero-height row is marked hidden and reported in hidden_rows.
    assert rows_by_idx[2].hidden is True
    assert "hidden_rows" in kinds(ir)
    assert 2 in kinds(ir)["hidden_rows"][0].rows
    # Hidden column B is excluded from visible cells and reported in hidden_columns.
    all_cells = {c.ref for r in sheet.rows for c in r.cells}
    assert "B1" not in all_cells
    assert "B3" not in all_cells
    assert "A3" in all_cells
    assert "C3" in all_cells
    [col_finding] = kinds(ir)["hidden_columns"]
    assert col_finding.cells == ("B1", "B3")
    assert col_finding.count == 2


def test_counting_mode_reports_the_same_cells_without_building_the_ir() -> None:
    data = xlsx(
        [
            Sheet(
                "Quote",
                worksheet(
                    '<row r="1"><c r="A1"><v>1</v></c><c r="B1" s="0"/></row>'
                    '<row r="4" hidden="1"><c r="C4"><f>A1</f></c></row>'
                    '<row r="5"><c r="A5"/></row>',
                    head='<dimension ref="A1:C5"/>',
                ),
            ),
            Sheet("Notes", worksheet('<row r="2"><c r="B2"><v>3</v></c></row>'), "hidden"),
        ]
    )
    stats = count_workbook_cells(data, IngestionLimits())
    ir = ingest(data)
    assert ir.workbook is not None
    assert stats.cells == sum(len(r.cells) for s in ir.workbook.sheets for r in s.rows) == 3
    quote, notes = stats.sheets
    assert (quote.cells, quote.rows, quote.hidden_rows, quote.styled_empty_cells) == (2, 2, 1, 2)
    assert (quote.declared_dimension, quote.observed_extent) == ("A1:C5", "A1:C4")
    assert (notes.name, notes.state, notes.observed_extent) == ("Notes", "hidden", "B2:B2")
    assert stats.inflated_bytes > 0


# --- Hidden-column ranges and the per-cell clock (M7) -------------------------------------


def test_hidden_column_ranges_merge_into_sorted_disjoint_intervals() -> None:
    ranges = ColumnRanges()
    for lo, hi in ((10, 12), (1, 3), (4, 4), (11, 20), (30, 30), (2, 2)):
        ranges.add(lo, hi)
    # Overlapping (10-12, 11-20) and adjacent (1-3, 4) ranges coalesce; 30 stays apart.
    assert ranges.intervals() == [(1, 4), (10, 20), (30, 30)]
    assert [col in ranges for col in (1, 4, 5, 9, 10, 20, 21, 29, 30, 31)] == [
        True, True, False, False, True, True, False, False, True, False,
    ]  # fmt: skip
    ranges.add(5, 9)  # an addition after a lookup re-merges
    assert ranges.intervals() == [(1, 20), (30, 30)]


def test_thousands_of_hidden_col_entries_are_merged_and_cells_excluded() -> None:
    # 6,000 single-column entries in reverse order: every odd column of 1..12,000 is hidden.
    cols = "".join(f'<col min="{c}" max="{c}" hidden="1"/>' for c in range(11_999, 0, -2))
    cells = "".join(f'<c r="{cell_ref(1, c)}"><v>{c}</v></c>' for c in range(1, 12_001))
    data = xlsx(
        [Sheet("Quote", worksheet(f'<row r="1">{cells}</row>', head=f"<cols>{cols}</cols>"))]
    )
    ir = ingest(data)
    kept = [cell.col for row in sheet_of(ir).rows for cell in row.cells]
    assert kept == list(range(2, 12_001, 2))
    [col_finding] = kinds(ir)["hidden_columns"]
    assert col_finding.count == 6_000
    # Contiguous entries collapse to one interval, so lookups bisect a short list.
    contiguous = ColumnRanges()
    for c in range(16_384, 0, -1):
        contiguous.add(c, c)
    assert contiguous.intervals() == [(1, 16_384)]


def test_one_wide_row_checks_the_wall_clock_every_cell_interval() -> None:
    class CountingBudget:
        limits = IngestionLimits()
        checks = 0

        def check_clock(self) -> None:
            self.checks += 1

    width = 3 * CELL_CLOCK_INTERVAL + 1
    cells = "".join(f'<c r="{cell_ref(1, c)}"><v>1</v></c>' for c in range(1, width + 1))
    xml = worksheet(f'<row r="1">{cells}</row>').encode("utf-8")
    budget = CountingBudget()
    scan_sheet(io.BytesIO(xml), "xl/worksheets/sheet1.xml", cast(Budget, budget), 0, None)
    # A single row never reaches ROW_CLOCK_INTERVAL, so only the cell interval fires.
    assert budget.checks == 3
