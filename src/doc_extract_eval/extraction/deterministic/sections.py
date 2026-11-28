"""The scopes that stated subtotals and totals cover (SPEC §5.6 step 3).

A subtotal covers the items since the previous subtotal or section header. A
carried-forward or brought-forward row restates the running subtotal without
ending the section. A footer total covers every item of the sheet plus the
footer charges (freight, tax) above it; a charge row states its own amount and
covers nothing. Stated totals are compared, never written back.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from doc_extract_eval.domain import lexicon as nz
from doc_extract_eval.domain.canonical import quantize_extended_price
from doc_extract_eval.domain.models import CellIR

from .rows import RowClass

Status = Literal["match", "mismatch", "unverifiable"]


@dataclass(frozen=True)
class Section:
    summary: RowClass
    item_rows: tuple[int, ...]
    charges: tuple[RowClass, ...]

    @property
    def scope(self) -> str:
        label = " ".join((self.summary.label or self.summary.kind).split())
        return f"{label} (r{self.summary.row.index})"

    @property
    def rows(self) -> tuple[int, ...]:
        return (*self.item_rows, *(c.row.index for c in self.charges), self.summary.row.index)


def sections(rows: Sequence[RowClass]) -> tuple[Section, ...]:
    out: list[Section] = []
    open_items: list[int] = []
    sheet_items: list[int] = []
    charges: list[RowClass] = []
    for row in rows:
        index = row.row.index
        if row.kind == "item":
            open_items.append(index)
            sheet_items.append(index)
        elif row.kind == "section_header":
            open_items = []
        elif row.kind == "carried_forward":
            out.append(Section(row, tuple(open_items), ()))
        elif row.kind == "subtotal":
            out.append(Section(row, tuple(open_items), ()))
            open_items = []
        elif row.kind == "footer_total" and row.charge:
            charges.append(row)
        elif row.kind == "footer_total":
            out.append(Section(row, tuple(sheet_items), tuple(charges)))
    return tuple(out)


def stated_amount(cell: CellIR | None, separator: nz.DecimalSeparator) -> Decimal | None:
    if cell is None or cell.lexical is None:
        return None
    return nz.read_number(cell.lexical, cell.kind, separator)


def check(
    section: Section,
    extended: Mapping[int, Decimal | None],
    separator: nz.DecimalSeparator,
) -> tuple[Decimal, Decimal | None, Status]:
    """(computed sum, stated value, status) of one section over per-row extended prices."""
    values = [extended.get(row) for row in section.item_rows]
    values += [stated_amount(charge.stated, separator) for charge in section.charges]
    computed = quantize_extended_price(sum((v for v in values if v is not None), Decimal(0)))
    stated = stated_amount(section.summary.stated, separator)
    if stated is None or any(v is None for v in values):
        return computed, stated, "unverifiable"
    return computed, stated, "match" if computed == quantize_extended_price(stated) else "mismatch"
