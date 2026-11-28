"""Per-item salvage of a line-item reply that failed validation (SPEC §5.5).

Strict validation of `LlmLineItems` is all-or-nothing: one under-cited field
fails the whole reply. The adapter still sends its single bounded repair, and it
returns every reply text that failed validation. `salvage_line_items` then
assembles the call's items one `item_id` (workbook, sheet, row) at a time:

1. the first reply's item, if it validates on its own;
2. otherwise the repair's item, if it validates on its own, so a repair that
   returns fewer items never deletes a salvaged one;
3. otherwise the item's latest version (the repair's, else the first reply's),
   in which each field that still fails validation abstains `SCHEMA_INVALID`.

An item whose anchor does not validate cannot be placed and is left out. The
call has `failed` when no reply validated as a whole or when any item needed
step 3; its units then record `schema_invalid` and the run is `partial`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from doc_extract_eval.domain.models import CellRef, LineItem, item_id_for

from .schemas import (
    FIELD_MODELS,
    LINE_FIELD_NAMES,
    A1Text,
    LlmLineItem,
    LlmLineItems,
    SheetText,
    to_line_item,
)

_PLACEHOLDER: dict[str, Any] = {
    "value": None,
    "evidence": [],
    "derivation": None,
    "abstain_reason": None,
}


class _Anchor(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    anchor_sheet: SheetText
    anchor_cell: A1Text


@dataclass(frozen=True)
class Salvaged:
    items: tuple[LineItem, ...]
    failed: bool  # part of the call's output still fails validation after the repair


@dataclass
class _Reply:
    valid: dict[str, LlmLineItem] = field(default_factory=dict)
    invalid: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    order: list[str] = field(default_factory=list)  # item ids, first occurrence first


def _item_id(anchor: _Anchor | LlmLineItem, workbook_id: str) -> str:
    return item_id_for(
        CellRef(doc_id=workbook_id, sheet=anchor.anchor_sheet, cell=anchor.anchor_cell)
    )


def _parse(text: str, workbook_id: str) -> _Reply:
    reply = _Reply()
    try:
        data = json.loads(text)
    except ValueError:
        return reply
    raw_items = data.get("line_items") if isinstance(data, dict) else None
    for raw in raw_items if isinstance(raw_items, list) else []:
        if not isinstance(raw, dict):
            continue
        try:
            key = _item_id(_Anchor.model_validate(raw), workbook_id)
        except ValidationError:
            continue  # no valid anchor: the item cannot be placed
        if key in reply.order:
            continue
        reply.order.append(key)
        try:
            reply.valid[key] = LlmLineItem.model_validate(raw)
        except ValidationError:
            reply.invalid[key] = raw
    return reply


def _validated(reply: LlmLineItems, workbook_id: str) -> _Reply:
    out = _Reply()
    for item in reply.line_items:
        key = _item_id(item, workbook_id)
        if key not in out.valid:
            out.valid[key] = item
            out.order.append(key)
    return out


def field_salvaged(raw: Mapping[str, Any], workbook_id: str) -> LineItem:
    """``raw`` with each field that fails validation on its own abstaining `SCHEMA_INVALID`."""
    anchor = _Anchor.model_validate(raw)
    data: dict[str, Any] = {
        "anchor_sheet": anchor.anchor_sheet,
        "anchor_cell": anchor.anchor_cell,
        "line_no": raw.get("line_no") if isinstance(raw.get("line_no"), str) else None,
    }
    invalid = set()
    for name in LINE_FIELD_NAMES:
        model = FIELD_MODELS[name]
        try:
            data[name] = model.model_validate(raw.get(name))
        except ValidationError:
            data[name] = model.model_validate(_PLACEHOLDER)
            invalid.add(name)
    return to_line_item(LlmLineItem.model_validate(data), workbook_id, frozenset(invalid))


def salvage_line_items(
    invalid_outputs: Sequence[str], repaired: LlmLineItems | None, workbook_id: str
) -> Salvaged:
    """Assemble a call's items from its invalid replies and, if it validated, its repair."""
    first = _parse(invalid_outputs[0], workbook_id)
    if repaired is not None:
        repair = _validated(repaired, workbook_id)
    elif len(invalid_outputs) > 1:
        repair = _parse(invalid_outputs[1], workbook_id)
    else:
        repair = _Reply()  # the repair was never answered (budget or provider error)
    seen = set(first.order)
    items: list[LineItem] = []
    failed = repaired is None
    for key in [*first.order, *(k for k in repair.order if k not in seen)]:
        if key in first.valid:
            items.append(to_line_item(first.valid[key], workbook_id))
        elif key in repair.valid:
            items.append(to_line_item(repair.valid[key], workbook_id))
        else:
            raw = repair.invalid.get(key) or first.invalid[key]
            items.append(field_salvaged(raw, workbook_id))
            failed = True
    return Salvaged(tuple(items), failed)
