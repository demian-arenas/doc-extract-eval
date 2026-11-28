"""Totals reconciliation (SPEC §5.6 step 3).

Per section and sheet, the extended prices of the merged base items are summed
in `Decimal` and compared with each stated subtotal or total that has a cached
value. Stated totals describe the sheet before any amendment, so the base items
are what they are compared with. They never overwrite a line value.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from doc_extract_eval.domain.models import CellRef, LineItem, ReconciliationEntry

from .deterministic import Extraction, check


def reconcile(extraction: Extraction, items: Sequence[LineItem]) -> tuple[ReconciliationEntry, ...]:
    if extraction.workbook_id is None:
        return ()
    entries: list[ReconciliationEntry] = []
    for analysis in extraction.sheets:
        name = analysis.sheet.name
        extended: dict[int, Decimal | None] = {
            item.anchor.row: item.extended_price.value
            for item in items
            if item.anchor.sheet == name
        }
        for section in analysis.sections:
            computed, stated, status = check(section, extended, analysis.separator)
            cell = section.summary.stated
            entries.append(
                ReconciliationEntry(
                    doc_id=extraction.workbook_id,
                    sheet=name,
                    scope=section.scope,
                    stated=None
                    if cell is None
                    else CellRef(doc_id=extraction.workbook_id, sheet=name, cell=cell.ref),
                    stated_value=stated,
                    computed=computed,
                    status=status,
                )
            )
    return tuple(entries)
