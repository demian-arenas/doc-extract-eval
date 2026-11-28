"""`run_arm` for the rule-free arms `llm_only` and `llm_only_verified` (SPEC §5.1).

`llm_only` extracts the final values of the whole package. Before any call, the
package is partitioned deterministically into `package` calls of at most
`MAX_ROWS_PER_CALL` rendered rows (`render.package_calls`), so a long table never
goes out as one call. On ``finish_reason=length`` a call's units are still halved
in canonical order (by sheet, then by row range) and re-issued, to a depth of 3.
Each item is kept only inside its call's scope, once per (sheet, row), in
canonical order. A reply that fails validation is salvaged item by item
(`salvage.salvage_line_items`), and a call whose output still fails after the
single repair records its units `schema_invalid`. `llm_only_verified` sends
byte-identical requests and returns ``verify(llm_only result, ir)``: the
verifier never changes what is sent.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from doc_extract_eval.domain.models import (
    DocumentIR,
    EscalationUnit,
    ExtractionResult,
    LineItem,
    RunConfig,
    StageCost,
)
from doc_extract_eval.llm.budget import BudgetGuard
from doc_extract_eval.llm.client import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    CallRecord,
    LlmClient,
    LlmRequest,
    LlmResponse,
    Outcome,
)

from .render import (
    MAX_SPLIT_DEPTH,
    PackageUnit,
    package_calls,
    package_messages,
    split_units,
    unit_rows,
)
from .salvage import salvage_line_items
from .schemas import SCHEMA_NAMES, LlmLineItems, response_schema, to_line_item
from .verify import verify

RULE_FREE = frozenset({"llm_only", "llm_only_verified"})
UnitOutcome = Literal[
    "sent", "budget_exceeded", "provider_error", "output_truncated", "schema_invalid"
]
_UNIT_OUTCOME: dict[Outcome, UnitOutcome] = {
    "ok": "sent",
    "schema_invalid": "schema_invalid",
    "refused": "sent",
    "budget_exceeded": "budget_exceeded",
    "provider_error": "provider_error",
    "truncated": "output_truncated",
}
_PARTIAL = frozenset({"budget_exceeded", "provider_error", "schema_invalid"})


@dataclass(frozen=True)
class ArmOutcome:
    """One arm's result on one package, with its cost stages and run status."""

    result: ExtractionResult
    stages: tuple[StageCost, ...]
    status: Literal["succeeded", "partial"]
    models_returned: tuple[str, ...]


@dataclass
class _Calls:
    items: list[LineItem] = field(default_factory=list)
    dropped: int = 0
    units: list[EscalationUnit] = field(default_factory=list)
    records: list[CallRecord] = field(default_factory=list)


def _unit_record(
    ir: DocumentIR, unit: PackageUnit, rows: Sequence[int], outcome: UnitOutcome
) -> EscalationUnit:
    assert ir.workbook is not None
    return EscalationUnit(
        unit_id=f"{ir.workbook.doc_id}!{unit.sheet}!r{unit.first_row}-r{unit.last_row}",
        tier="sheet",
        doc_id=ir.workbook.doc_id,
        sheet=unit.sheet,
        rows=tuple(rows),
        clause=None,
        rule_f2=Decimal(0),  # llm_only has no gate: every unit is sent unscored
        outcome=outcome,
    )


def _inside(item: LineItem, units: Sequence[PackageUnit]) -> bool:
    return any(
        item.anchor.sheet == unit.sheet and unit.first_row <= item.anchor.row <= unit.last_row
        for unit in units
    )


def _package_call(
    ir: DocumentIR,
    config: RunConfig,
    client: LlmClient,
    units: tuple[PackageUnit, ...],
    depth: int,
    guards: tuple[BudgetGuard, ...],
    max_output_tokens: int,
    calls: _Calls,
) -> None:
    request = LlmRequest(
        call_type="package",
        messages=package_messages(ir, units, config.framing, config.hidden_rendering),
        response_model=LlmLineItems,
        schema_name=SCHEMA_NAMES["package"],
        json_schema=response_schema("package"),
        max_output_tokens=max_output_tokens,
        repeat_index=config.repeat_index,
        budgets=guards,
    )
    response = client.complete(request)
    calls.records.extend(response.calls)
    if response.outcome == "truncated" and depth < MAX_SPLIT_DEPTH:
        halves = split_units(ir, units, config.hidden_rendering)
        if halves is not None:
            for half in halves:
                _package_call(ir, config, client, half, depth + 1, guards, max_output_tokens, calls)
            return
    assert ir.workbook is not None
    items, failed = _reply_items(response, ir.workbook.doc_id)
    outcome = _UNIT_OUTCOME[response.outcome]
    if failed and outcome == "sent":
        outcome = "schema_invalid"
    for unit in units:
        calls.units.append(
            _unit_record(ir, unit, unit_rows(ir, unit, config.hidden_rendering), outcome)
        )
    for item in items:
        if _inside(item, units):
            calls.items.append(item)
        else:
            calls.dropped += 1


def _reply_items(response: LlmResponse, workbook_id: str) -> tuple[tuple[LineItem, ...], bool]:
    """The call's items, and whether part of its output still failed validation."""
    payload = response.payload if isinstance(response.payload, LlmLineItems) else None
    if response.invalid_outputs:
        salvaged = salvage_line_items(response.invalid_outputs, payload, workbook_id)
        return salvaged.items, salvaged.failed
    if response.outcome == "ok" and payload is not None:
        return tuple(to_line_item(item, workbook_id) for item in payload.line_items), False
    return (), False


def _canonical(ir: DocumentIR, calls: _Calls) -> tuple[LineItem, ...]:
    """One item per (sheet, row), the first in call order, sorted by (sheet position, row)."""
    kept: dict[str, LineItem] = {}
    for item in calls.items:
        if item.item_id in kept:  # item_id names the anchor's (workbook, sheet, row)
            calls.dropped += 1
        else:
            kept[item.item_id] = item
    if ir.workbook is None:
        return tuple(kept.values())
    position = {sheet.name: sheet.position for sheet in ir.workbook.sheets}
    return tuple(sorted(kept.values(), key=lambda i: (position[i.anchor.sheet], i.anchor.row)))


def _llm_stage(records: Sequence[CallRecord]) -> StageCost:
    return StageCost(
        stage="llm",
        latency_ms=sum(r.latency_ms for r in records),
        llm_calls=len(records),
        prompt_tokens=sum(r.usage.prompt_tokens for r in records),
        cached_prompt_tokens=sum(r.usage.cached_prompt_tokens for r in records),
        completion_tokens=sum(r.usage.completion_tokens for r in records),
        reasoning_tokens=sum(r.usage.reasoning_tokens for r in records),
        usd=sum((r.cost_usd for r in records), Decimal(0)),
    )


def _local_stage(stage: Literal["verify"]) -> StageCost:
    # Local stages report 0 ms so replayed metrics stay bit-reproducible.
    return StageCost(
        stage=stage,
        latency_ms=0,
        llm_calls=0,
        prompt_tokens=0,
        cached_prompt_tokens=0,
        completion_tokens=0,
        reasoning_tokens=0,
        usd=Decimal(0),
    )


def execute_arm(
    ir: DocumentIR,
    config: RunConfig,
    client: LlmClient,
    *,
    budgets: tuple[BudgetGuard, ...] = (),
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
) -> ArmOutcome:
    """Run a rule-free arm on one package; ``budgets`` add invocation-wide guards."""
    if config.arm not in RULE_FREE:
        raise ValueError(f"run_arm supports {sorted(RULE_FREE)} so far, not {config.arm!r}")
    guards = (BudgetGuard(config.budget_usd), *budgets)
    calls = _Calls()
    for units in package_calls(ir, config.hidden_rendering):
        _package_call(ir, config, client, units, 0, guards, max_output_tokens, calls)
    result = ExtractionResult(
        line_items=_canonical(ir, calls),
        amendments=(),
        unconsumed_clauses=(),
        hidden_content=tuple(f for f in ir.findings if f.kind in {"hidden_sheet", "hidden_rows"}),
        reconciliation=(),
        det_llm_disagreements=(),
        escalation_units=tuple(calls.units),
        dropped_unrequested_items=calls.dropped,
        row_signals=(),
    )
    stages = [_llm_stage(calls.records)]
    if config.verifier:
        result = verify(result, ir)
        stages.append(_local_stage("verify"))
    partial = any(unit.outcome in _PARTIAL for unit in calls.units)
    models = sorted({r.model_returned for r in calls.records if r.model_returned is not None})
    return ArmOutcome(
        result=result,
        stages=tuple(stages),
        status="partial" if partial else "succeeded",
        models_returned=tuple(models),
    )


def run_arm(
    ir: DocumentIR,
    config: RunConfig,
    client: LlmClient,
    *,
    budgets: tuple[BudgetGuard, ...] = (),
) -> ExtractionResult:
    """The `ExtractionResult` of one arm on one package."""
    return execute_arm(ir, config, client, budgets=budgets).result
