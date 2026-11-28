"""Metamorphic relations of the deterministic arm on every dev package (SPEC §8).

Each transformation of a package's IR must leave the arm's output unchanged,
apart from anchor and evidence addresses where rows or documents moved, and the
exact scaling where prices were scaled. Outputs are compared as multisets of
field values and abstention reasons, so row order and addresses drop out.
`hybrid` is not covered: every dev package escalates at least one unit.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable
from decimal import Decimal
from typing import Any

import pytest
from pydantic import BaseModel

from doc_extract_eval.domain.a1 import cell_ref, parse_range, range_ref
from doc_extract_eval.domain.enums import AmendmentOp
from doc_extract_eval.domain.models import (
    CellIR,
    DocumentIR,
    LineItem,
    RowIR,
    SheetIR,
    TextDocIR,
)
from doc_extract_eval.domain.semantic import build_document_ir
from doc_extract_eval.domain.text import segment_sentences
from doc_extract_eval.extraction.deterministic import LINE_FIELDS, extract
from doc_extract_eval.extraction.deterministic.grammar import parse_header
from doc_extract_eval.extraction.gate import HEADER_CONFIDENCE_FLOOR
from evals.synth.splits import build_dev
from tests.det_support import deterministic

DEV = {p.gold.package_id: p.ir for p in build_dev().packages}
PACKAGES = sorted(DEV)
SCALE = Decimal(100)

Signature = tuple[Any, ...]


def signature(item: LineItem) -> Signature:
    """An item's values and abstention reasons, without addresses."""
    fields = (getattr(item, name) for name in LINE_FIELDS)
    return (item.line_no, *((f.value, f.abstain_reason) for f in fields))


def output(ir: DocumentIR) -> Counter[Signature]:
    return Counter(signature(i) for i in deterministic(ir).result.line_items)


def rebuild(
    ir: DocumentIR,
    sheets: Iterable[SheetIR] | None = None,
    texts: Iterable[TextDocIR] | None = None,
) -> DocumentIR:
    assert ir.workbook is not None
    workbook = ir.workbook
    if sheets is not None:
        workbook = workbook.model_copy(update={"sheets": tuple(sheets)})
    return build_document_ir(ir.package_id, workbook, ir.texts if texts is None else texts)


def sheets_of(ir: DocumentIR) -> tuple[SheetIR, ...]:
    assert ir.workbook is not None
    return ir.workbook.sheets


def validated[M: BaseModel](model: M, **update: Any) -> M:
    return type(model).model_validate({**model.model_dump(), **update})


def move_row(row: RowIR, index: int, *, hidden: bool | None = None) -> RowIR:
    cells = tuple(validated(c, row=index, ref=cell_ref(index, c.col)) for c in row.cells)
    return RowIR(index=index, hidden=row.hidden if hidden is None else hidden, cells=cells)


def item_blocks(ir: DocumentIR, sheet: SheetIR) -> list[list[int]]:
    """Runs of consecutive item rows the arm reads on ``sheet``, outside merged ranges."""
    extraction = extract(ir, header_confidence_floor=HEADER_CONFIDENCE_FLOOR)
    analysis = extraction.sheet(sheet.name)
    if analysis is None:
        return []
    merged = {
        r for m in sheet.merged_ranges for r in range(parse_range(m)[0], parse_range(m)[2] + 1)
    }
    rows = sorted(i.anchor.row for i in analysis.items if i.anchor.row not in merged)
    blocks: list[list[int]] = []
    for index in rows:
        if blocks and blocks[-1][-1] == index - 1:
            blocks[-1].append(index)
        else:
            blocks.append([index])
    return [b for b in blocks if len(b) > 1]


# --- Transformations --------------------------------------------------------------------------


def pad(ir: DocumentIR) -> DocumentIR:
    """Styled empty padding at 100× the populated cells, declared as the sheet's dimension."""
    padded = [
        validated(
            s,
            styled_empty_cells=100 * max(1, sum(len(r.cells) for r in s.rows)),
            declared_dimension="A1:XFD1048576",
        )
        for s in sheets_of(ir)
    ]
    return rebuild(ir, padded)


def lie_about_dimension(ir: DocumentIR) -> DocumentIR:
    return rebuild(ir, [validated(s, declared_dimension="A1:B2") for s in sheets_of(ir)])


def reorder_and_rename(ir: DocumentIR) -> DocumentIR:
    reordered = reversed(sheets_of(ir))
    renamed = [validated(s, name=f"Sheet {n}", position=n) for n, s in enumerate(reordered)]
    return rebuild(ir, renamed)


def permute_rows(ir: DocumentIR) -> DocumentIR:
    """Reverse each run of consecutive item rows; each row keeps its own line number."""
    out = []
    for sheet in sheets_of(ir):
        target: dict[int, int] = {}
        for block in item_blocks(ir, sheet):
            target.update(zip(block, reversed(block), strict=True))
        rows = sorted(
            (move_row(r, target.get(r.index, r.index)) for r in sheet.rows), key=lambda r: r.index
        )
        out.append(validated(sheet, rows=rows))
    return rebuild(ir, out)


def shift_range(merged: str, at: int) -> str:
    """A merged range after inserting a row at ``at``."""
    top, left, bottom, right = parse_range(merged)
    return range_ref(top + (top >= at), left, bottom + (bottom >= at), right)


def inject_hidden_row(ir: DocumentIR) -> DocumentIR:
    """A hidden copy of an item row inside the first item run; rows below shift down."""
    out = []
    done = False
    for sheet in sheets_of(ir):
        blocks = item_blocks(ir, sheet)
        if done or not blocks:
            out.append(sheet)
            continue
        at = blocks[0][1]
        source = next(r for r in sheet.rows if r.index == at)
        rows = [move_row(r, r.index + 1) if r.index >= at else r for r in sheet.rows]
        rows.append(move_row(source, at, hidden=True))

        merged = tuple(shift_range(m, at) for m in sheet.merged_ranges)
        out.append(validated(sheet, rows=sorted(rows, key=lambda r: r.index), merged_ranges=merged))
        done = True
    assert done
    return rebuild(ir, out)


_NUMERIC = re.compile(r"^(?P<pre>[^\d]*?)(?P<num>\d(?:[\d.,]*\d)?)(?P<post>(?: per \d+|/[A-Z]+)?)$")
_SWAP = str.maketrans(".,", ",.")


def _map_text_numbers(
    sheet: SheetIR, fn: Callable[[CellIR, re.Match[str]], CellIR | None]
) -> SheetIR:
    rows = []
    for row in sheet.rows:
        cells = []
        for c in row.cells:
            m = _NUMERIC.match(c.lexical) if c.kind == "text" and c.lexical else None
            cells.append((fn(c, m) if m else None) or c)
        rows.append(validated(row, cells=cells))
    return validated(sheet, rows=rows)


def _render(c: CellIR) -> CellIR:
    """A typed number as the text a decimal-comma locale displays for its format."""
    if c.kind != "number" or c.lexical is None:
        return c
    value = Decimal(c.lexical)
    if c.format_code == '"$"#,##0.00':
        text = "$" + f"{value:,.2f}".translate(_SWAP)
    else:
        assert c.format_code in (None, "General"), c.format_code
        text = f"{value:f}".translate(_SWAP)
    return validated(c, kind="text", lexical=text)


def swap_separators(ir: DocumentIR) -> DocumentIR:
    """Render every number with the other decimal separator; typed numbers become text."""

    def swap(c: CellIR, m: re.Match[str]) -> CellIR | None:
        if not re.search(r"[.,]", m["num"]):
            return None
        return validated(c, lexical=m["pre"] + m["num"].translate(_SWAP) + m["post"])

    out = []
    for sheet in sheets_of(ir):
        sheet = _map_text_numbers(sheet, swap)
        rows = [validated(r, cells=[_render(c) for c in r.cells]) for r in sheet.rows]
        out.append(validated(sheet, rows=rows))
    return rebuild(ir, out)


def scale_prices(ir: DocumentIR) -> DocumentIR:
    """Every amount in the price and extended columns × 100, in the sheet's own rendering."""
    extraction = extract(ir, header_confidence_floor=HEADER_CONFIDENCE_FLOOR)
    out = []
    for sheet in sheets_of(ir):
        analysis = extraction.sheet(sheet.name)
        if analysis is None or not analysis.detected:
            out.append(sheet)
            continue
        cols = {
            analysis.table.columns[r]
            for r in ("unit_price", "extended")
            if r in analysis.table.columns
        }
        comma = analysis.separator == ","

        def scaled_text(
            c: CellIR, m: re.Match[str], cols: set[int] = cols, comma: bool = comma
        ) -> CellIR | None:
            if c.col not in cols:
                return None
            raw = m["num"].replace("." if comma else ",", "").replace(",", ".")
            places = len(raw.partition(".")[2])
            value = (Decimal(raw) * SCALE).quantize(Decimal(1).scaleb(-places))
            text = f"{value:f}"
            return validated(
                c, lexical=m["pre"] + (text.replace(".", ",") if comma else text) + m["post"]
            )

        sheet = _map_text_numbers(sheet, scaled_text)
        rows = []
        for row in sheet.rows:
            cells = [
                validated(c, lexical=f"{Decimal(c.lexical) * SCALE:f}")
                if c.kind == "number" and c.col in cols and c.lexical
                else c
                for c in row.cells
            ]
            rows.append(validated(row, cells=cells))
        out.append(validated(sheet, rows=rows))
    return rebuild(ir, out)


def split_addendum(ir: DocumentIR) -> DocumentIR:
    """The first addendum split into two files that keep its header and sentence order."""
    first, *rest = ir.texts
    header = parse_header(first)
    end = max(first.sentences[i].end for i in header.sentences)
    head, body = first.text[:end], first.text[end:]
    lines = [line for line in body.split("\n") if line.strip()]
    half = (len(lines) + 1) // 2
    stem, dot, ext = first.doc_id.rpartition(".")
    parts = []
    for n, chunk in enumerate((lines[:half], lines[half:]), start=1):
        doc_id = f"{stem}-part{n}{dot}{ext}"
        text = head + "\n\n" + "\n".join(chunk) + "\n"
        parts.append(
            validated(first, doc_id=doc_id, text=text, sentences=segment_sentences(doc_id, text))
        )
    return rebuild(ir, texts=(*parts, *rest))


# --- Relations --------------------------------------------------------------------------------

UNCHANGED = {
    "padding_100x": pad,
    "lying_dimension": lie_about_dimension,
    "sheet_reorder_and_rename": reorder_and_rename,
    "row_permutation": permute_rows,
    "hidden_injected_row": inject_hidden_row,
    "decimal_separator_swap": swap_separators,
    "addendum_split": split_addendum,
}


@pytest.mark.parametrize("relation", sorted(UNCHANGED))
def test_the_transformation_leaves_the_output_unchanged(relation: str) -> None:
    transform = UNCHANGED[relation]
    changed = [p for p in PACKAGES if output(transform(DEV[p])) != output(DEV[p])]
    assert changed == []


def _price_ops(ir: DocumentIR) -> bool:
    extraction = extract(ir, header_confidence_floor=HEADER_CONFIDENCE_FLOOR)
    return any(op.op is AmendmentOp.SET_EXTENDED_PRICE for op in extraction.ops)


QUANTUM = {"unit_price": Decimal("0.0001"), "extended_price": Decimal("0.01")}


def scaling_breaks(ir: DocumentIR) -> list[str]:
    """Fields that do not scale: a stated price must scale exactly; a value computed from
    prices (pack, basis, discount, recomputed total) may differ by its last rounding step."""
    before = {i.item_id: i for i in deterministic(ir).result.line_items}
    after = {i.item_id: i for i in deterministic(scale_prices(ir)).result.line_items}
    assert before.keys() == after.keys()  # scaling moves no row
    broken = []
    for item_id, old in before.items():
        new = after[item_id]
        for name in LINE_FIELDS:
            a, b = getattr(old, name), getattr(new, name)
            if a.abstain_reason != b.abstain_reason or (a.value is None) != (b.value is None):
                broken.append(f"{item_id}.{name}")
            elif name not in QUANTUM or a.value is None:
                if a.value != b.value:
                    broken.append(f"{item_id}.{name}")
            elif a.derivation is None or a.derivation.kind == "identity":
                if b.value != a.value * SCALE:
                    broken.append(f"{item_id}.{name}")
            elif abs(b.value / SCALE - a.value) > QUANTUM[name]:
                broken.append(f"{item_id}.{name}")
    return broken


def test_scaling_prices_scales_exactly_the_price_fields() -> None:
    packages = [p for p in PACKAGES if not _price_ops(DEV[p])]  # a stated total in prose stays put
    assert len(packages) >= 12
    broken = {p: b for p in packages if (b := scaling_breaks(DEV[p]))}
    assert broken == {}


def test_each_transformation_really_changes_the_input() -> None:
    ir = DEV[PACKAGES[0]]
    for transform in (*UNCHANGED.values(), scale_prices):
        assert transform(ir).semantic_sha256 != ir.semantic_sha256 or transform in (
            pad,
            lie_about_dimension,
        )
