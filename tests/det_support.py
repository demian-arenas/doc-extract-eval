"""Hand-built quote sheets and addenda for the deterministic rules, gate, and hybrid tests.

Every package here is a constructed `DocumentIR` in the shape of the dev
dialects A–D: a context title, one header row, then data rows. Nothing here
is model output.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from doc_extract_eval.domain.models import (
    DocumentIR,
    LineItem,
    RowIR,
    RunConfig,
    SheetIR,
    TextDocIR,
)
from doc_extract_eval.extraction.deterministic import rules_sha
from doc_extract_eval.extraction.gate import gate_config_sha
from doc_extract_eval.extraction.pipeline import ArmOutcome, execute_arm
from doc_extract_eval.extraction.render import prompt_sha, schema_sha
from tests.ir_support import cell, package, row, sheet, text_doc
from tests.llm_support import PRICING

HEADER = ("Pos.", "Part No.", "Description", "Qty", "Unit", "Unit Price", "Line Total", "Lead time")
COLS = "ABCDEFGH"
FIRST_LINE = 3  # row 1 is the context title, row 2 the header

Value = str | None


def line(
    index: int,
    pos: Value = None,
    sku: Value = None,
    desc: Value = None,
    qty: Value = None,
    uom: Value = None,
    price: Value = None,
    total: Value = None,
    lead: Value = None,
) -> RowIR:
    values = (pos, sku, desc, qty, uom, price, total, lead)
    cells = [cell(f"{c}{index}", v) for c, v in zip(COLS, values, strict=True) if v is not None]
    return row(index, *cells)


def item_row(index: int, n: int, **overrides: Value) -> RowIR:
    """Line ``n`` at row ``index``: a clean, reconciling row unless ``overrides`` say otherwise."""
    qty, price = overrides.get("qty", "2"), overrides.get("price", "3.50")
    plain = qty is not None and price is not None and _plain(qty, price)
    values: dict[str, Value] = {
        "pos": str(n),
        "sku": f"RL-{100 * n}",
        "desc": f"galvanized bracket type {chr(64 + n)}",
        "qty": qty,
        "uom": "pcs",
        "price": price,
        "total": str(Decimal(qty) * Decimal(price)) if plain and qty and price else None,
        "lead": "14",
    }
    values.update(overrides)
    return line(index, **values)


def hide(r: RowIR) -> RowIR:
    return r.model_copy(update={"hidden": True})


def _plain(*values: str) -> bool:
    try:
        for value in values:
            Decimal(value)
    except ArithmeticError:
        return False
    return True


def quote_sheet(
    *rows: RowIR,
    name: str = "Quote",
    position: int = 0,
    header: Sequence[str] = HEADER,
    title: str = "Prices in EUR",
    state: str = "visible",
    merged: tuple[str, ...] = (),
) -> SheetIR:
    head = row(2, *(cell(f"{c}2", h) for c, h in zip(COLS, header, strict=False)))
    return sheet(
        name,
        row(1, cell("A1", title)),
        head,
        *rows,
        position=position,
        state=state,
        merged=merged,
    )


def addendum(doc_id: str, *sentences: str, revision: int | None = 2) -> TextDocIR:
    head = "" if revision is None else f"Revision {revision}\nEffective date: 2026-03-01\n\n"
    return text_doc(doc_id, head + "\n".join(sentences) + "\n")


def build(*sheets: SheetIR, texts: tuple[TextDocIR, ...] = ()) -> DocumentIR:
    return package(*sheets, texts=texts)


def config(arm: str = "deterministic", budget: str = "1") -> RunConfig:
    llm = arm != "deterministic"
    rules = arm in ("deterministic", "hybrid", "hybrid_verified")
    return RunConfig(
        arm=arm,  # type: ignore[arg-type]
        provider_mode="replay" if llm else "deterministic",
        model_requested=PRICING.model if llm else None,
        framing="delimited",
        hidden_rendering="omit",
        budget_usd=Decimal(budget),
        repeat_index=0,
        limits_sha="0" * 64,
        rules_sha=rules_sha() if rules else None,
        gate_config_sha=gate_config_sha() if rules else None,
        prompt_sha=prompt_sha(arm) if llm else None,  # type: ignore[arg-type]
        schema_sha=schema_sha(arm) if llm else None,  # type: ignore[arg-type]
        pricing_sha=PRICING.sha if llm else None,
    )


def deterministic(ir: DocumentIR) -> ArmOutcome:
    """The deterministic arm; `execute_arm` raises if any claim fails the invariant `verify`."""
    return execute_arm(ir, config(), None)


def by_line(items: Sequence[LineItem]) -> dict[str | None, LineItem]:
    return {i.line_no: i for i in items}
