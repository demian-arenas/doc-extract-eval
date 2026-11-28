"""Merge of LLM base values into the deterministic base items (SPEC §5.6 step 1).

Deterministic non-null fields always win. An LLM value fills a deterministic
abstention, except ``EXPLICIT_UNANSWERABLE``, which stays null. A disagreement
on an escalated row is recorded, never resolved by the LLM. A tier 1 sheet
takes its LLM items whole. LLM items for anchors nobody requested are dropped
and counted.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from doc_extract_eval.domain.canonical import decimal_str
from doc_extract_eval.domain.enums import AbstainReason
from doc_extract_eval.domain.models import Disagreement, FieldValue, LineItem

from .deterministic import LINE_FIELDS


@dataclass(frozen=True)
class Merged:
    items: tuple[LineItem, ...]  # canonical (sheet position, row) order
    disagreements: tuple[Disagreement, ...]
    dropped: int


def _text(value: Any) -> str:
    return decimal_str(value) if isinstance(value, Decimal) else str(value)


def merge(
    base: Sequence[LineItem],
    llm: Sequence[LineItem],
    *,
    whole_sheets: Collection[str],
    requested: Collection[tuple[str, int]],
    positions: Mapping[str, int],
) -> Merged:
    by_id = {item.item_id: item for item in base}
    merged = dict(by_id)
    disagreements: list[Disagreement] = []
    dropped = 0
    for item in llm:
        key = (item.anchor.sheet, item.anchor.row)
        if item.anchor.sheet in whole_sheets and item.item_id not in by_id:
            merged.setdefault(item.item_id, item)
            continue
        det = by_id.get(item.item_id)
        if det is None or key not in requested:
            dropped += 1
            continue
        fields: dict[str, FieldValue[Any]] = {}
        for name in LINE_FIELDS:
            ours, theirs = getattr(det, name), getattr(item, name)
            if ours.value is not None:
                if theirs.value is not None and theirs.value != ours.value:
                    disagreements.append(
                        Disagreement(
                            item_id=det.item_id,
                            field=name,  # type: ignore[arg-type]
                            deterministic_value=_text(ours.value),
                            llm_value=_text(theirs.value),
                        )
                    )
                continue
            if ours.abstain_reason is AbstainReason.EXPLICIT_UNANSWERABLE:
                continue
            if theirs.value is not None:
                fields[name] = theirs
        line_no = det.line_no if det.line_no is not None else item.line_no
        merged[det.item_id] = det.model_copy(update={**fields, "line_no": line_no})
    ordered = sorted(
        merged.values(), key=lambda i: (positions.get(i.anchor.sheet, 1 << 30), i.anchor.row)
    )
    return Merged(tuple(ordered), tuple(disagreements), dropped)
