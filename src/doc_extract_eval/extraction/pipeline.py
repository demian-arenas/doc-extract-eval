"""`run_arm` for the rule-free arms `llm_only` and `llm_only_verified` (SPEC §5.1).

`llm_only` issues one `package` call over the whole package and keeps the final
values it returns. On ``finish_reason=length`` the call's units are halved in
canonical order (by sheet, then by row range) and re-issued, to a depth of 3.
`llm_only_verified` sends byte-identical requests and returns
``verify(llm_only result, ir)``: the verifier never changes what is sent.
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
    Outcome,
)

from .render import (
    MAX_SPLIT_DEPTH,
    PackageUnit,
    package_messages,
    package_units,
    split_units,
    unit_rows,
)
from .schemas import SCHEMA_NAMES, LlmLineItems, response_schema, to_line_item
from .verify import verify

RULE_FREE = frozenset({"llm_only", "llm_only_verified"})
UnitOutcome = Literal["sent", "budget_exceeded", "provider_error", "output_truncated"]
_UNIT_OUTCOME: dict[Outcome, UnitOutcome] = {
    "ok": "sent",
    "schema_invalid": "sent",
    "refused": "sent",
    "budget_exceeded": "budget_exceeded",
    "provider_error": "provider_error",
    "truncated": "output_truncated",
}
_PARTIAL = frozenset({"budget_exceeded", "provider_error"})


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
    outcome = _UNIT_OUTCOME[response.outcome]
    for unit in units:
        calls.units.append(
            _unit_record(ir, unit, unit_rows(ir, unit, config.hidden_rendering), outcome)
        )
    payload = response.payload
    if response.outcome != "ok" or not isinstance(payload, LlmLineItems):
        return
    assert ir.workbook is not None
    for llm_item in payload.line_items:
        item = to_line_item(llm_item, ir.workbook.doc_id)
        if _inside(item, units):
            calls.items.append(item)
        else:
            calls.dropped += 1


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
    units = package_units(ir, config.hidden_rendering)
    if units:
        _package_call(ir, config, client, units, 0, guards, max_output_tokens, calls)
    kept: list[LineItem] = []
    seen: set[str] = set()
    for item in calls.items:
        if item.item_id in seen:
            calls.dropped += 1
            continue
        seen.add(item.item_id)
        kept.append(item)
    result = ExtractionResult(
        line_items=tuple(kept),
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
