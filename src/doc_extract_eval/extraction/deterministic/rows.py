"""Row classification (SPEC §5.2): items, the four negative kinds, notes, and other rows.

A summary row carries a summary keyword in its label (or, without a label, a
stated amount equal to the running sum of the items above it) and no quantity
or unit price. An item row has a description and at least one of SKU,
quantity, unit price, or extended price. A text-only row is a section header,
or a note when it says the quantities that follow are in packs; a note makes
the unit of measure of the following items ambiguous until the next non-item
row.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from doc_extract_eval.domain import lexicon as nz
from doc_extract_eval.domain.canonical import quantize_extended_price
from doc_extract_eval.domain.models import CellIR, RowIR

from .headers import Table
from .vocabulary import CARRIED_KEYWORDS, CHARGE_KEYWORDS, FOOTER_KEYWORDS, SUBTOTAL_KEYWORDS

RowKind = Literal[
    "item", "subtotal", "carried_forward", "footer_total", "section_header", "note", "other"
]
SUMMARY_KINDS = frozenset({"subtotal", "carried_forward", "footer_total"})
_QUANTITY_WORDS = frozenset({"quantity", "quantities", "qty"})
_WORD = re.compile(r"[a-z]+")


@dataclass(frozen=True)
class RowClass:
    row: RowIR
    kind: RowKind
    label: str | None
    stated: CellIR | None  # the extended-price cell of a summary row
    keyword: bool  # the label carries a summary keyword
    charge: bool = False  # a footer charge such as freight, added to the totals below it


def _filled(cell: CellIR | None) -> bool:
    return cell is not None and (
        cell.formula_state == "uncached"
        or (cell.lexical is not None and bool(cell.lexical.strip()))
    )


def keyword_kind(label: str) -> tuple[RowKind, bool] | None:
    """The summary kind a row label names, and whether it is a charge.

    A keyword matches the whole label or a label prefix followed by a space, colon, or dash.
    """
    text = nz.norm(label)
    table: tuple[tuple[RowKind, tuple[str, ...], bool], ...] = (
        ("carried_forward", CARRIED_KEYWORDS, False),
        ("subtotal", SUBTOTAL_KEYWORDS, False),
        ("footer_total", FOOTER_KEYWORDS, False),
        ("footer_total", CHARGE_KEYWORDS, True),
    )
    for kind, keywords, charge in table:
        for keyword in keywords:
            if text == keyword or re.match(rf"{re.escape(keyword)}(?:[\s:\-–]|$)", text):
                return kind, charge
    return None


def _is_note(text: str) -> bool:
    words = set(_WORD.findall(nz.norm(text)))
    return bool(words & _QUANTITY_WORDS) and bool(words & nz.PACK_WORDS)


def _label(row: RowIR, table: Table) -> str | None:
    desc = table.cell(row, "description")
    if desc is not None and desc.kind == "text" and desc.lexical and desc.lexical.strip():
        return desc.lexical
    texts = [c.lexical for c in row.cells if c.kind == "text" and c.lexical and c.lexical.strip()]
    return texts[0] if len(texts) == 1 else None


def classify_rows(table: Table, separator: nz.DecimalSeparator) -> tuple[RowClass, ...]:
    """Classify every data row of a detected table, in row order."""
    out: list[RowClass] = []
    running = Decimal(0)
    since_summary = 0
    for row in table.data_rows():
        cells = {role: table.cell(row, role) for role in ("description", "quantity", "unit_price")}
        ext = table.cell(row, "extended")
        sku = table.cell(row, "sku")
        label = _label(row, table)
        named = keyword_kind(label) if label is not None else None
        values_free = not _filled(cells["quantity"]) and not _filled(cells["unit_price"])
        has_desc = _filled(cells["description"]) and (
            cells["description"] is not None and cells["description"].kind == "text"
        )
        kind: RowKind
        stated = ext if _filled(ext) else None
        if named is not None and values_free:
            kind = named[0]
        elif has_desc and (
            _filled(sku)
            or _filled(cells["quantity"])
            or _filled(cells["unit_price"])
            or _filled(ext)
        ):
            kind = "item"
        elif all(c.kind == "text" for c in row.cells) and label is not None:
            kind = "note" if _is_note(label) else "section_header"
        elif values_free and stated is not None and since_summary > 0 and label is None:
            amount = (
                nz.read_number(stated.lexical, stated.kind, separator)
                if stated.lexical is not None
                else None
            )
            kind = (
                "subtotal"
                if amount is not None and quantize_extended_price(amount) == running
                else "other"
            )
        else:
            kind = "other"
        if kind == "item" and ext is not None and ext.lexical is not None:
            amount = nz.read_number(ext.lexical, ext.kind, separator)
            if amount is not None:
                running += quantize_extended_price(amount)
            since_summary += 1
        elif kind in SUMMARY_KINDS:
            running = Decimal(0)
            since_summary = 0
        out.append(
            RowClass(
                row=row,
                kind=kind,
                label=label,
                stated=stated if kind in SUMMARY_KINDS else None,
                keyword=named is not None,
                charge=named is not None and named[1] and kind == "footer_total",
            )
        )
    return tuple(out)
