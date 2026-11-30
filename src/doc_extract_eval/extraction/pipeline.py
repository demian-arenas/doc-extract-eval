"""`run_arm`: the five arms of SPEC §5.1 on one package.

`deterministic` runs the rules alone: `extract`, the deterministic ops, the
unconsumed-clause marks, and reconciliation; `verify` then runs as an
invariant check, which raises on any failed deterministic claim.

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

`hybrid` runs the deterministic pass, the three-tier gate (`gate`), one `rows`
call for the tier 1–2 units, and one `amendments` call for the tier 3 clauses,
whose line index comes from the unverified merge. `hybrid_verified` sends the
same calls and differs only in assembly: it verifies the LLM row items before
the merge, each LLM proposal before application, and the assembled result.

An optional ``stage`` hook wraps each local stage (`StageName`) in a context
manager, so the service surface can observe stages (for example with spans)
without this layer importing it. A stage runs at most once per arm.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from doc_extract_eval.domain.canonical import canonical_json
from doc_extract_eval.domain.enums import AbstainReason
from doc_extract_eval.domain.models import (
    AmendmentProposal,
    DocumentIR,
    EscalationUnit,
    ExtractionResult,
    IngestionFinding,
    LineItem,
    RowSignals,
    RunConfig,
    SpanRef,
    StageCost,
)
from doc_extract_eval.llm.budget import BudgetGuard, Pricing, worst_case_usd
from doc_extract_eval.llm.client import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    CallRecord,
    LlmClient,
    LlmRequest,
    LlmResponse,
    Outcome,
)
from doc_extract_eval.llm.systemone import SystemOneClient

from . import gate
from .amend import Applied, Op, amend, apply_ops, deterministic_op, mark_unconsumed
from .deterministic import LINE_FIELDS, Extraction, extract, row_signals
from .jev import (
    JevTrace,
    audit_headers_with_jev,
    chunk_row_units,
    filter_injection_clauses,
    filter_tier2_with_jev,
    find_omitted_visible_rows,
    mask_suppressed_fields,
    rows_messages_jev,
)
from .merge import Merged, merge
from .reconcile import reconcile
from .render import (
    CONTEXT_ROWS,
    MAX_SPLIT_DEPTH,
    PackageUnit,
    RowsRequest,
    amendments_messages,
    package_calls,
    package_messages,
    rows_messages,
    split_units,
    unit_rows,
)
from .salvage import salvage_line_items
from .schemas import (
    SCHEMA_NAMES,
    LlmLineItems,
    LlmProposals,
    response_schema,
    to_line_item,
    to_proposal,
)
from .verify import DocumentIndex, admit_llm_items, verify

RULE_FREE = frozenset({"llm_only", "llm_only_verified"})
CHUNKED_ARMS = frozenset({"hybrid_chunked", "hybrid_chunked_verified"})
JEV_ARMS = frozenset({"hybrid_jev", "hybrid_jev_verified"})
StageName = Literal["extract.deterministic", "gate", "amendments.apply", "verify", "reconcile"]
StageHook = Callable[[StageName], AbstractContextManager[object]]


def no_stage(name: StageName) -> AbstractContextManager[object]:
    """The default stage hook: observes nothing."""
    return nullcontext()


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


def _llm_stage(
    records: Sequence[CallRecord], stage: Literal["systemone", "llm", "amendments"] = "llm"
) -> StageCost:
    return StageCost(
        stage=stage,
        latency_ms=sum(r.latency_ms for r in records),
        llm_calls=len(records),
        prompt_tokens=sum(r.usage.prompt_tokens for r in records),
        cached_prompt_tokens=sum(r.usage.cached_prompt_tokens for r in records),
        completion_tokens=sum(r.usage.completion_tokens for r in records),
        reasoning_tokens=sum(r.usage.reasoning_tokens for r in records),
        usd=sum((r.cost_usd for r in records), Decimal(0)),
    )


def _local_stage(stage: Literal["deterministic", "gate", "verify", "reconcile"]) -> StageCost:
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


# --- Deterministic pass -------------------------------------------------------------------------

_OUTCOME_REASON: Mapping[UnitOutcome, AbstainReason] = {
    "budget_exceeded": AbstainReason.BUDGET_EXCEEDED,
    "provider_error": AbstainReason.PROVIDER_ERROR,
    "output_truncated": AbstainReason.OUTPUT_TRUNCATED,
}


@dataclass(frozen=True)
class _DetPass:
    extraction: Extraction
    index: DocumentIndex
    ops: tuple[Op, ...]
    applied: Applied
    items: tuple[LineItem, ...]  # the deterministic arm's final items
    unconsumed: tuple[SpanRef, ...]
    signals: tuple[RowSignals, ...]


def _hidden_findings(ir: DocumentIR) -> tuple[IngestionFinding, ...]:
    return tuple(f for f in ir.findings if f.kind in {"hidden_sheet", "hidden_rows"})


def _unconsumed(extraction: Extraction, applied: Applied) -> tuple[SpanRef, ...]:
    return tuple(
        c.span for c in extraction.clauses if c.commercial and c.span not in applied.consumed
    )


def _applied_targets(applied: Applied) -> frozenset[str]:
    return frozenset(
        applied.targets[p.proposal_id]
        for p in applied.proposals
        if p.status == "applied" and p.proposal_id in applied.targets
    )


def _apply_deterministic(
    extraction: Extraction, index: DocumentIndex, ops: tuple[Op, ...]
) -> tuple[Applied, tuple[SpanRef, ...], tuple[LineItem, ...]]:
    applied = apply_ops(extraction.items, ops, index)
    unconsumed = _unconsumed(extraction, applied)
    texts = {c.span: c.text for c in extraction.clauses}
    items = mark_unconsumed(
        applied.items,
        extraction.items,
        [(texts[span], AbstainReason.UNPARSED_AMENDMENT) for span in unconsumed],
    )
    return applied, unconsumed, items


def _deterministic_pass(
    ir: DocumentIR, stage: StageHook = no_stage, *, final: bool = False
) -> _DetPass:
    """The rules, their own amendment ops, and the row signals.

    For the ``deterministic`` arm (``final``) the ops are the arm's amendment
    application, so they run in the ``amendments.apply`` stage; a hybrid arm
    applies amendments later, and this pass stays inside ``extract.deterministic``.
    """
    with stage("extract.deterministic"):
        extraction = extract(ir, header_confidence_floor=gate.GATE_CONFIG.header_confidence_floor)
        index = DocumentIndex(ir)
        ops = tuple(deterministic_op(p, index.text_order[p.clause.doc_id]) for p in extraction.ops)
        if not final:
            applied, unconsumed, items = _apply_deterministic(extraction, index, ops)
    if final:
        with stage("amendments.apply"):
            applied, unconsumed, items = _apply_deterministic(extraction, index, ops)
    signals = row_signals(
        extraction,
        ir,
        final={item.item_id: item for item in items},
        applied_targets=_applied_targets(applied),
        unconsumed=unconsumed,
    )
    return _DetPass(extraction, index, ops, applied, items, unconsumed, signals)


def _deterministic_arm(ir: DocumentIR, stage: StageHook) -> ArmOutcome:
    det = _deterministic_pass(ir, stage, final=True)
    with stage("reconcile"):
        reconciliation = reconcile(det.extraction, det.extraction.items)
    result = ExtractionResult(
        line_items=det.items,
        amendments=det.applied.proposals,
        unconsumed_clauses=det.unconsumed,
        hidden_content=_hidden_findings(ir),
        reconciliation=reconciliation,
        det_llm_disagreements=(),
        escalation_units=(),
        dropped_unrequested_items=0,
        row_signals=det.signals,
    )
    with stage("verify"):
        verify(result, ir)  # the invariant check: raises if any deterministic claim fails
    stages = (_local_stage("deterministic"), _local_stage("reconcile"))
    return ArmOutcome(result=result, stages=stages, status="succeeded", models_returned=())


# --- Hybrid arms ----------------------------------------------------------------------------------


def _row_requests(extraction: Extraction, units: Sequence[gate.Unit]) -> tuple[RowsRequest, ...]:
    """The ``rows`` call content for ``units``, in canonical (sheet position, row) order."""
    requests = []
    for analysis in extraction.sheets:
        name = analysis.sheet.name
        mine = [u for u in units if u.sheet == name]
        if not mine:
            continue
        if any(u.tier == "sheet" for u in mine):
            rows = tuple(r.index for r in analysis.sheet.rows if not r.hidden)
            requests.append(RowsRequest(analysis.sheet.position, name, True, rows))
            continue
        header = [
            r.index
            for r in analysis.sheet.rows
            if not r.hidden and r.index <= analysis.table.last_header_row
        ][-CONTEXT_ROWS:]
        rows = tuple(sorted({r for u in mine for r in u.rows}))
        requests.append(RowsRequest(analysis.sheet.position, name, False, rows, tuple(header)))
    return tuple(requests)


def _line_index(items: Sequence[LineItem]) -> tuple[dict[str, str | None], ...]:
    return tuple(
        {"line_no": i.line_no, "sku": i.sku.value, "description": i.description.value}
        for i in items
    )


def _clause_spans(units: Sequence[gate.Unit]) -> tuple[SpanRef, ...]:
    return tuple(sorted((u.span for u in units if u.span is not None), key=_span_key))


def _span_key(span: SpanRef) -> tuple[str, int]:
    return (span.doc_id, span.start)


def _request(
    call_type: Literal["rows", "amendments"],
    messages: tuple[dict[str, str], ...],
    config: RunConfig,
    guards: tuple[BudgetGuard, ...],
    max_output_tokens: int,
) -> LlmRequest:
    return LlmRequest(
        call_type=call_type,
        messages=messages,
        response_model=LlmLineItems if call_type == "rows" else LlmProposals,
        schema_name=SCHEMA_NAMES[call_type],
        json_schema=response_schema(call_type),
        max_output_tokens=max_output_tokens,
        repeat_index=config.repeat_index,
        budgets=guards,
    )


def _estimate(
    messages: tuple[dict[str, str], ...], call_type: str, tokens: int, p: Pricing
) -> Decimal:
    body = canonical_json({"messages": list(messages), "schema": response_schema(call_type)})
    return worst_case_usd(len(body), tokens, p)


def _plan_cost(
    ir: DocumentIR,
    extraction: Extraction,
    config: RunConfig,
    max_output_tokens: int,
    pricing: Pricing | None,
) -> Any:
    """Worst-case USD of the calls a unit set needs (the gate's planning estimate)."""

    def cost(selected: Sequence[gate.Unit]) -> Decimal:
        if pricing is None:
            return Decimal(0)
        total = Decimal(0)
        rows = [u for u in selected if u.tier != "addendum_residual"]
        clauses = _clause_spans(selected)
        if rows:
            requests = _row_requests(extraction, rows)
            messages = rows_messages(ir, requests, config.framing, config.hidden_rendering)
            total += _estimate(messages, "rows", max_output_tokens, pricing)
        if clauses:
            index = _line_index(extraction.items)
            messages = amendments_messages(ir, clauses, index, config.framing)
            total += _estimate(messages, "amendments", max_output_tokens, pricing)
        return total

    return cost


@dataclass
class _RowsCall:
    items: list[LineItem] = field(default_factory=list)
    outcomes: dict[str, UnitOutcome] = field(default_factory=dict)
    records: list[CallRecord] = field(default_factory=list)


def _rows_call(
    ir: DocumentIR,
    extraction: Extraction,
    config: RunConfig,
    client: LlmClient,
    units: tuple[gate.Unit, ...],
    depth: int,
    guards: tuple[BudgetGuard, ...],
    max_output_tokens: int,
    calls: _RowsCall,
) -> None:
    requests = _row_requests(extraction, units)
    messages = rows_messages(ir, requests, config.framing, config.hidden_rendering)
    response = client.complete(_request("rows", messages, config, guards, max_output_tokens))
    calls.records.extend(response.calls)
    if response.outcome == "truncated" and depth < MAX_SPLIT_DEPTH and len(units) > 1:
        middle = (len(units) + 1) // 2
        for half in (units[:middle], units[middle:]):
            _rows_call(
                ir, extraction, config, client, half, depth + 1, guards, max_output_tokens, calls
            )
        return
    assert ir.workbook is not None
    items, failed = _reply_items(response, ir.workbook.doc_id)
    outcome = _UNIT_OUTCOME[response.outcome]
    if failed and outcome == "sent":
        outcome = "schema_invalid"
    for unit in units:
        calls.outcomes[unit.unit_id] = outcome
    calls.items.extend(items)


def _amendments_call(
    ir: DocumentIR,
    extraction: Extraction,
    config: RunConfig,
    client: LlmClient,
    clauses: tuple[SpanRef, ...],
    line_index: tuple[dict[str, str | None], ...],
    guards: tuple[BudgetGuard, ...],
    max_output_tokens: int,
) -> tuple[tuple[AmendmentProposal, ...], UnitOutcome, tuple[CallRecord, ...]]:
    messages = amendments_messages(ir, clauses, line_index, config.framing)
    response = client.complete(_request("amendments", messages, config, guards, max_output_tokens))
    outcome = _UNIT_OUTCOME[response.outcome]
    payload = response.payload if isinstance(response.payload, LlmProposals) else None
    if response.outcome != "ok" or payload is None:
        if response.invalid_outputs and outcome == "sent":
            outcome = "schema_invalid"
        return (), outcome, response.calls
    proposals = []
    for proposal in payload.proposals:
        header = extraction.headers.get(proposal.addendum_doc_id)
        proposals.append(
            to_proposal(
                proposal,
                None if header is None else header.effective_date,
                None if header is None else header.revision_num,
            )
        )
    return tuple(proposals), outcome, response.calls


def _fill_reason(
    items: Sequence[LineItem], reasons: Mapping[str, AbstainReason]
) -> tuple[LineItem, ...]:
    """Abstained fields of rows whose unit failed take that unit's outcome as their reason."""
    out = []
    for item in items:
        reason = reasons.get(item.item_id)
        if reason is None:
            out.append(item)
            continue
        update = {}
        for name in LINE_FIELDS:
            value = getattr(item, name)
            if (
                value.value is None
                and value.abstain_reason is not AbstainReason.EXPLICIT_UNANSWERABLE
                and value.proposed_value is None
            ):
                update[name] = value.model_copy(update={"abstain_reason": reason})
        out.append(item.model_copy(update=update))
    return tuple(out)


def _hybrid_arm(
    ir: DocumentIR,
    config: RunConfig,
    client: LlmClient,
    budgets: tuple[BudgetGuard, ...],
    max_output_tokens: int,
    pricing: Pricing | None,
    stage: StageHook,
) -> ArmOutcome:
    assert ir.workbook is not None
    verified = config.verifier
    det = _deterministic_pass(ir, stage)
    extraction, index = det.extraction, det.index
    with stage("gate"):
        ordered = gate.units(extraction, det.signals, det.applied.consumed, index.text_order)
        cost = _plan_cost(ir, extraction, config, max_output_tokens, pricing)
        sent, skipped = gate.plan(ordered, cost, config.budget_usd)
    guards = (BudgetGuard(config.budget_usd), *budgets)
    outcomes: dict[str, UnitOutcome] = {u.unit_id: "budget_exceeded" for u in skipped}

    # Tiers 1-2: one rows call for base values of the requested rows.
    row_units = tuple(
        sorted((u for u in sent if u.tier != "addendum_residual"), key=lambda u: u.order)
    )
    rows = _RowsCall()
    if row_units:
        _rows_call(ir, extraction, config, client, row_units, 0, guards, max_output_tokens, rows)
    outcomes.update(rows.outcomes)
    findings = list(_hidden_findings(ir))
    raw_items: Sequence[LineItem] = rows.items
    arm_items = raw_items
    if verified:  # Gate (a): verified LLM row items; hidden-anchored ones are dropped.
        arm_items, dropped_hidden = admit_llm_items(raw_items, index)
        findings.extend(dropped_hidden)
    whole = {u.sheet for u in row_units if u.tier == "sheet" and u.sheet is not None}
    requested = {
        (u.sheet, r) for u in row_units if u.tier == "row" and u.sheet is not None for r in u.rows
    }
    positions = {s.name: s.position for s in ir.workbook.sheets}
    failed_rows = {
        f"{u.doc_id}!{u.sheet}!{r}": _OUTCOME_REASON[outcomes[u.unit_id]]
        for u in (*row_units, *skipped)
        if u.tier == "row" and outcomes.get(u.unit_id) in _OUTCOME_REASON
        for r in u.rows
    }
    base = _fill_reason(extraction.items, failed_rows)

    def merged(items: Sequence[LineItem]) -> Merged:
        return merge(base, items, whole_sheets=whole, requested=requested, positions=positions)

    unverified = merged(raw_items)
    arm = merged(arm_items) if verified else unverified

    # Tier 3: one amendments call, its line index from the unverified merge.
    clause_units = tuple(u for u in sent if u.tier == "addendum_residual")
    clauses = _clause_spans(clause_units)
    proposals: tuple[AmendmentProposal, ...] = ()
    amendment_records: tuple[CallRecord, ...] = ()
    if clauses:
        proposals, outcome, amendment_records = _amendments_call(
            ir,
            extraction,
            config,
            client,
            clauses,
            _line_index(unverified.items),
            guards,
            max_output_tokens,
        )
        outcomes.update({u.unit_id: outcome for u in clause_units})

    # Gate (b): in hybrid_verified, a proposal applies only if it passes the clause checks.
    with stage("amendments.apply"):
        applied = amend(arm.items, det.ops, proposals, index, requested=clauses, verified=verified)
        all_proposals = applied.proposals
        texts = {c.span: c.text for c in extraction.clauses}
        clause_reason = {
            u.span: _OUTCOME_REASON.get(
                outcomes.get(u.unit_id, "sent"), AbstainReason.UNPARSED_AMENDMENT
            )
            for u in ordered
            if u.span is not None
        }
        unconsumed = _unconsumed(extraction, applied)
        items = mark_unconsumed(
            applied.items,
            arm.items,
            [
                (texts[span], clause_reason.get(span, AbstainReason.UNPARSED_AMENDMENT))
                for span in unconsumed
            ],
        )
    escalation = tuple(
        EscalationUnit(
            unit_id=u.unit_id,
            tier=u.tier,
            doc_id=u.doc_id,
            sheet=u.sheet,
            rows=u.rows,
            clause=u.span,
            rule_f2=u.rule_f2,
            outcome=outcomes.get(u.unit_id, "sent"),
        )
        for u in ordered
    )
    with stage("reconcile"):
        reconciliation = reconcile(extraction, arm.items)
    result = ExtractionResult(
        line_items=items,
        amendments=all_proposals,
        unconsumed_clauses=unconsumed,
        hidden_content=tuple(findings),
        reconciliation=reconciliation,
        det_llm_disagreements=arm.disagreements,
        escalation_units=escalation,
        dropped_unrequested_items=arm.dropped,
        row_signals=det.signals,
    )
    stages = [
        _local_stage("deterministic"),
        _local_stage("gate"),
        _llm_stage(rows.records),
        _llm_stage(amendment_records, "amendments"),
    ]
    if verified:
        # Gate (c): the assembled result, in topological order. Proposals were already
        # checked at gate (b) against the clauses they were requested with.
        with stage("verify"):
            result = verify(result, ir).model_copy(update={"amendments": all_proposals})
        stages.append(_local_stage("verify"))
    stages.append(_local_stage("reconcile"))
    records = (*rows.records, *amendment_records)
    partial = any(unit.outcome in _PARTIAL for unit in escalation)
    models = sorted({r.model_returned for r in records if r.model_returned is not None})
    return ArmOutcome(
        result=result,
        stages=tuple(stages),
        status="partial" if partial else "succeeded",
        models_returned=tuple(models),
    )


def _jev_rows_request_call(
    ir: DocumentIR,
    config: RunConfig,
    client: LlmClient,
    requests: tuple[RowsRequest, ...],
    depth: int,
    guards: tuple[BudgetGuard, ...],
    max_output_tokens: int,
    calls: _RowsCall,
    *,
    strip_comments: bool = False,
    include_hidden_sheets: bool = False,
) -> UnitOutcome:
    """Issue one chunked `rows` call with reactive halving on truncation."""
    messages = rows_messages_jev(
        ir,
        requests,
        config.framing,
        config.hidden_rendering,
        strip_comments=strip_comments,
        include_hidden_sheets=include_hidden_sheets,
    )
    response = client.complete(_request("rows", messages, config, guards, max_output_tokens))
    calls.records.extend(response.calls)
    if response.outcome == "truncated" and depth < MAX_SPLIT_DEPTH:
        halves: tuple[tuple[RowsRequest, ...], tuple[RowsRequest, ...]] | None = None
        if len(requests) > 1:
            cut = (len(requests) + 1) // 2
            halves = (requests[:cut], requests[cut:])
        elif len(requests) == 1 and len(requests[0].rows) >= 2:
            req = requests[0]
            cut = (len(req.rows) + 1) // 2
            first = RowsRequest(req.position, req.sheet, False, req.rows[:cut], req.header_rows)
            second = RowsRequest(req.position, req.sheet, False, req.rows[cut:], req.header_rows)
            halves = ((first,), (second,))
        if halves is not None:
            outcomes = [
                _jev_rows_request_call(
                    ir,
                    config,
                    client,
                    half,
                    depth + 1,
                    guards,
                    max_output_tokens,
                    calls,
                    strip_comments=strip_comments,
                    include_hidden_sheets=include_hidden_sheets and idx == 0,
                )
                for idx, half in enumerate(halves)
            ]
            for bad in ("budget_exceeded", "provider_error", "output_truncated", "schema_invalid"):
                if bad in outcomes:
                    return bad
            return "sent"
    assert ir.workbook is not None
    items, failed = _reply_items(response, ir.workbook.doc_id)
    outcome = _UNIT_OUTCOME[response.outcome]
    if failed and outcome == "sent":
        outcome = "schema_invalid"
    calls.items.extend(items)
    return outcome


def _plan_cost_jev(
    ir: DocumentIR,
    extraction: Extraction,
    config: RunConfig,
    max_output_tokens: int,
    pricing: Pricing | None,
) -> Any:
    """Worst-case USD of the chunked calls a unit set needs in `hybrid_jev`."""

    def cost(selected: Sequence[gate.Unit]) -> Decimal:
        if pricing is None:
            return Decimal(0)
        total = Decimal(0)
        rows = [u for u in selected if u.tier != "addendum_residual"]
        clauses = _clause_spans(selected)
        if rows:
            for idx, chunk in enumerate(chunk_row_units(extraction, rows)):
                messages = rows_messages_jev(
                    ir,
                    chunk,
                    config.framing,
                    config.hidden_rendering,
                    include_hidden_sheets=idx == 0,
                )
                total += _estimate(messages, "rows", max_output_tokens, pricing)
        if clauses:
            index = _line_index(extraction.items)
            messages = amendments_messages(ir, clauses, index, config.framing)
            total += _estimate(messages, "amendments", max_output_tokens, pricing)
        return total

    return cost


def _run_chunked_row_units(
    ir: DocumentIR,
    extraction: Extraction,
    config: RunConfig,
    client: LlmClient,
    row_units: tuple[gate.Unit, ...],
    guards: tuple[BudgetGuard, ...],
    max_output_tokens: int,
    rows: _RowsCall,
    outcomes: dict[str, UnitOutcome],
) -> None:
    """Proactively chunk Tier-1 sheets and Tier-2 rows at MAX_ROWS_PER_CALL and record outcomes."""
    for idx, chunk in enumerate(chunk_row_units(extraction, row_units)):
        chunk_outcome = _jev_rows_request_call(
            ir,
            config,
            client,
            chunk,
            0,
            guards,
            max_output_tokens,
            rows,
            include_hidden_sheets=idx == 0,
        )
        chunk_sheets = {req.sheet for req in chunk}
        chunk_row_keys = {(req.sheet, r) for req in chunk for r in req.rows}
        for unit in row_units:
            if unit.tier == "sheet" and unit.sheet in chunk_sheets:
                prev = outcomes.get(unit.unit_id)
                if prev in (None, "sent"):
                    outcomes[unit.unit_id] = chunk_outcome
            elif (
                unit.tier == "row"
                and unit.sheet is not None
                and any((unit.sheet, r) in chunk_row_keys for r in unit.rows)
            ):
                outcomes[unit.unit_id] = chunk_outcome


def _hybrid_jev_arm(
    ir: DocumentIR,
    config: RunConfig,
    client: LlmClient,
    systemone: SystemOneClient,
    budgets: tuple[BudgetGuard, ...],
    max_output_tokens: int,
    pricing: Pricing | None,
    stage: StageHook,
) -> ArmOutcome:
    assert ir.workbook is not None
    verified = config.verifier
    guards = (BudgetGuard(config.budget_usd), *budgets)
    trace = JevTrace()

    with stage("extract.deterministic"):
        raw_extraction = extract(
            ir, header_confidence_floor=gate.GATE_CONFIG.header_confidence_floor
        )
        index = DocumentIndex(ir)
        ops = tuple(
            deterministic_op(p, index.text_order[p.clause.doc_id]) for p in raw_extraction.ops
        )
    # Piece 1: System-1 header-role Choice + list-vs-net Noul audit.
    extraction = audit_headers_with_jev(
        raw_extraction,
        systemone,
        repeat_index=config.repeat_index,
        budgets=guards,
        trace=trace,
    )
    applied_det, unconsumed_det, det_items = _apply_deterministic(extraction, index, ops)
    signals = row_signals(
        extraction,
        ir,
        final={item.item_id: item for item in det_items},
        applied_targets=_applied_targets(applied_det),
        unconsumed=unconsumed_det,
    )

    with stage("gate"):
        ordered = gate.units(extraction, signals, applied_det.consumed, index.text_order)
        # Piece 2: row-level System-1 gating for unanswerable/ambiguous abstentions.
        gated = filter_tier2_with_jev(
            extraction,
            ordered,
            systemone,
            repeat_index=config.repeat_index,
            budgets=guards,
            trace=trace,
        )
        # Piece 3C: screen unconsumed addendum clauses for indirect prompt injections.
        row_candidates = [u for u in gated if u.tier != "addendum_residual"]
        clause_candidates = [u for u in gated if u.tier == "addendum_residual"]
        clean_clauses = filter_injection_clauses(
            ir,
            clause_candidates,
            systemone,
            repeat_index=config.repeat_index,
            budgets=guards,
            trace=trace,
        )
        filtered = tuple(
            sorted(
                (*row_candidates, *clean_clauses),
                key=lambda u: (u.order[0], -u.rule_f2, u.order[1], u.order[2]),
            )
        )
        cost = _plan_cost_jev(ir, extraction, config, max_output_tokens, pricing)
        sent, skipped = gate.plan(filtered, cost, config.budget_usd)

    outcomes: dict[str, UnitOutcome] = {u.unit_id: "budget_exceeded" for u in skipped}
    row_units = tuple(
        sorted((u for u in sent if u.tier != "addendum_residual"), key=lambda u: u.order)
    )
    rows = _RowsCall()
    if row_units:
        # Piece 3A: proactive 25-row chunking across Tier-1 sheets and Tier-2 rows.
        _run_chunked_row_units(
            ir, extraction, config, client, row_units, guards, max_output_tokens, rows, outcomes
        )

    whole = {u.sheet for u in row_units if u.tier == "sheet" and u.sheet is not None}
    # Piece 3B: visible-row anchor completeness check on Tier-1 sheets.
    if whole:
        recovery_reqs = find_omitted_visible_rows(
            extraction,
            whole,
            rows.items,
            systemone,
            repeat_index=config.repeat_index,
            budgets=guards,
            trace=trace,
        )
        if recovery_reqs:
            _jev_rows_request_call(
                ir,
                config,
                client,
                recovery_reqs,
                0,
                guards,
                max_output_tokens,
                rows,
                strip_comments=True,
            )

    findings = list(_hidden_findings(ir))
    raw_items: Sequence[LineItem] = mask_suppressed_fields(rows.items, trace.suppressed_fields)
    arm_items = raw_items
    if verified:
        arm_items, dropped_hidden = admit_llm_items(raw_items, index)
        findings.extend(dropped_hidden)
    requested = {
        (u.sheet, r) for u in row_units if u.tier == "row" and u.sheet is not None for r in u.rows
    }
    positions = {s.name: s.position for s in ir.workbook.sheets}
    failed_rows = {
        f"{u.doc_id}!{u.sheet}!{r}": _OUTCOME_REASON[outcomes[u.unit_id]]
        for u in (*row_units, *skipped)
        if u.tier == "row" and outcomes.get(u.unit_id) in _OUTCOME_REASON
        for r in u.rows
    }
    base = _fill_reason(extraction.items, failed_rows)

    def merged(items: Sequence[LineItem]) -> Merged:
        return merge(base, items, whole_sheets=whole, requested=requested, positions=positions)

    unverified = merged(raw_items)
    arm = merged(arm_items) if verified else unverified

    clause_units = tuple(u for u in sent if u.tier == "addendum_residual")
    clauses = _clause_spans(clause_units)
    proposals: tuple[AmendmentProposal, ...] = ()
    amendment_records: tuple[CallRecord, ...] = ()
    if clauses:
        proposals, outcome, amendment_records = _amendments_call(
            ir,
            extraction,
            config,
            client,
            clauses,
            _line_index(unverified.items),
            guards,
            max_output_tokens,
        )
        outcomes.update({u.unit_id: outcome for u in clause_units})

    with stage("amendments.apply"):
        applied = amend(arm.items, ops, proposals, index, requested=clauses, verified=verified)
        all_proposals = applied.proposals
        texts = {c.span: c.text for c in extraction.clauses}
        clause_reason = {
            u.span: _OUTCOME_REASON.get(
                outcomes.get(u.unit_id, "sent"), AbstainReason.UNPARSED_AMENDMENT
            )
            for u in filtered
            if u.span is not None
        }
        unconsumed = _unconsumed(extraction, applied)
        # Never mark flagged prompt-injection clauses as unparsed commercial amendments.
        mark_spans = [s for s in unconsumed if s not in trace.flagged_injection_clauses]
        items = mark_unconsumed(
            applied.items,
            arm.items,
            [
                (texts[span], clause_reason.get(span, AbstainReason.UNPARSED_AMENDMENT))
                for span in mark_spans
            ],
        )
    escalation = tuple(
        EscalationUnit(
            unit_id=u.unit_id,
            tier=u.tier,
            doc_id=u.doc_id,
            sheet=u.sheet,
            rows=u.rows,
            clause=u.span,
            rule_f2=u.rule_f2,
            outcome=outcomes.get(u.unit_id, "sent"),
        )
        for u in filtered
    )
    with stage("reconcile"):
        reconciliation = reconcile(extraction, arm.items)
    result = ExtractionResult(
        line_items=items,
        amendments=all_proposals,
        unconsumed_clauses=unconsumed,
        hidden_content=tuple(findings),
        reconciliation=reconciliation,
        det_llm_disagreements=arm.disagreements,
        escalation_units=escalation,
        dropped_unrequested_items=arm.dropped,
        row_signals=signals,
    )
    stages = [
        _local_stage("deterministic"),
        _local_stage("gate"),
        _llm_stage(trace.calls, "systemone"),
        _llm_stage(rows.records, "llm"),
        _llm_stage(amendment_records, "amendments"),
    ]
    if verified:
        with stage("verify"):
            result = verify(result, ir).model_copy(update={"amendments": all_proposals})
        stages.append(_local_stage("verify"))
    stages.append(_local_stage("reconcile"))
    records = (*trace.calls, *rows.records, *amendment_records)
    partial = any(unit.outcome in _PARTIAL for unit in escalation)
    models = sorted({r.model_returned for r in records if r.model_returned is not None})
    return ArmOutcome(
        result=result,
        stages=tuple(stages),
        status="partial" if partial else "succeeded",
        models_returned=tuple(models),
    )


def _hybrid_chunked_arm(
    ir: DocumentIR,
    config: RunConfig,
    client: LlmClient,
    budgets: tuple[BudgetGuard, ...],
    max_output_tokens: int,
    pricing: Pricing | None,
    stage: StageHook,
) -> ArmOutcome:
    """Ablation arm (ADR-004): v1 hybrid plus proactive 25-row chunking only (no System-1)."""
    assert ir.workbook is not None
    verified = config.verifier
    det = _deterministic_pass(ir, stage)
    extraction, index = det.extraction, det.index
    with stage("gate"):
        ordered = gate.units(extraction, det.signals, det.applied.consumed, index.text_order)
        cost = _plan_cost_jev(ir, extraction, config, max_output_tokens, pricing)
        sent, skipped = gate.plan(ordered, cost, config.budget_usd)
    guards = (BudgetGuard(config.budget_usd), *budgets)
    outcomes: dict[str, UnitOutcome] = {u.unit_id: "budget_exceeded" for u in skipped}

    row_units = tuple(
        sorted((u for u in sent if u.tier != "addendum_residual"), key=lambda u: u.order)
    )
    rows = _RowsCall()
    if row_units:
        _run_chunked_row_units(
            ir, extraction, config, client, row_units, guards, max_output_tokens, rows, outcomes
        )

    findings = list(_hidden_findings(ir))
    raw_items: Sequence[LineItem] = rows.items
    arm_items = raw_items
    if verified:
        arm_items, dropped_hidden = admit_llm_items(raw_items, index)
        findings.extend(dropped_hidden)
    whole = {u.sheet for u in row_units if u.tier == "sheet" and u.sheet is not None}
    requested = {
        (u.sheet, r) for u in row_units if u.tier == "row" and u.sheet is not None for r in u.rows
    }
    positions = {s.name: s.position for s in ir.workbook.sheets}
    failed_rows = {
        f"{u.doc_id}!{u.sheet}!{r}": _OUTCOME_REASON[outcomes[u.unit_id]]
        for u in (*row_units, *skipped)
        if u.tier == "row" and outcomes.get(u.unit_id) in _OUTCOME_REASON
        for r in u.rows
    }
    base = _fill_reason(extraction.items, failed_rows)

    def merged(items: Sequence[LineItem]) -> Merged:
        return merge(base, items, whole_sheets=whole, requested=requested, positions=positions)

    unverified = merged(raw_items)
    arm = merged(arm_items) if verified else unverified

    clause_units = tuple(u for u in sent if u.tier == "addendum_residual")
    clauses = _clause_spans(clause_units)
    proposals: tuple[AmendmentProposal, ...] = ()
    amendment_records: tuple[CallRecord, ...] = ()
    if clauses:
        proposals, outcome, amendment_records = _amendments_call(
            ir,
            extraction,
            config,
            client,
            clauses,
            _line_index(unverified.items),
            guards,
            max_output_tokens,
        )
        outcomes.update({u.unit_id: outcome for u in clause_units})

    with stage("amendments.apply"):
        applied = amend(arm.items, det.ops, proposals, index, requested=clauses, verified=verified)
        all_proposals = applied.proposals
        texts = {c.span: c.text for c in extraction.clauses}
        clause_reason = {
            u.span: _OUTCOME_REASON.get(
                outcomes.get(u.unit_id, "sent"), AbstainReason.UNPARSED_AMENDMENT
            )
            for u in ordered
            if u.span is not None
        }
        unconsumed = _unconsumed(extraction, applied)
        items = mark_unconsumed(
            applied.items,
            arm.items,
            [
                (texts[span], clause_reason.get(span, AbstainReason.UNPARSED_AMENDMENT))
                for span in unconsumed
            ],
        )
    escalation = tuple(
        EscalationUnit(
            unit_id=u.unit_id,
            tier=u.tier,
            doc_id=u.doc_id,
            sheet=u.sheet,
            rows=u.rows,
            clause=u.span,
            rule_f2=u.rule_f2,
            outcome=outcomes.get(u.unit_id, "sent"),
        )
        for u in ordered
    )
    with stage("reconcile"):
        reconciliation = reconcile(extraction, arm.items)
    result = ExtractionResult(
        line_items=items,
        amendments=all_proposals,
        unconsumed_clauses=unconsumed,
        hidden_content=tuple(findings),
        reconciliation=reconciliation,
        det_llm_disagreements=arm.disagreements,
        escalation_units=escalation,
        dropped_unrequested_items=arm.dropped,
        row_signals=det.signals,
    )
    stages = [
        _local_stage("deterministic"),
        _local_stage("gate"),
        _llm_stage(rows.records),
        _llm_stage(amendment_records, "amendments"),
    ]
    if verified:
        with stage("verify"):
            result = verify(result, ir).model_copy(update={"amendments": all_proposals})
        stages.append(_local_stage("verify"))
    stages.append(_local_stage("reconcile"))
    records = (*rows.records, *amendment_records)
    partial = any(unit.outcome in _PARTIAL for unit in escalation)
    models = sorted({r.model_returned for r in records if r.model_returned is not None})
    return ArmOutcome(
        result=result,
        stages=tuple(stages),
        status="partial" if partial else "succeeded",
        models_returned=tuple(models),
    )


def execute_arm(
    ir: DocumentIR,
    config: RunConfig,
    client: LlmClient | None,
    *,
    systemone: SystemOneClient | None = None,
    budgets: tuple[BudgetGuard, ...] = (),
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    pricing: Pricing | None = None,
    stage: StageHook = no_stage,
) -> ArmOutcome:
    """Run one arm on one package; ``budgets`` add invocation-wide guards.

    ``pricing`` lets the gate plan its units under the run budget by worst-case
    cost; without it every unit is planned, and the budget guards still bound
    every call. ``stage`` wraps each local stage that the arm runs.
    """
    if config.arm == "deterministic":
        return _deterministic_arm(ir, stage)
    if config.arm in CHUNKED_ARMS:
        if client is None:
            raise ValueError(f"the {config.arm} arm needs an LLM client")
        return _hybrid_chunked_arm(ir, config, client, budgets, max_output_tokens, pricing, stage)
    if config.arm in JEV_ARMS:
        if client is None or systemone is None:
            raise ValueError(f"the {config.arm} arm needs both an LLM client and a SystemOneClient")
        return _hybrid_jev_arm(
            ir, config, client, systemone, budgets, max_output_tokens, pricing, stage
        )
    if config.arm not in RULE_FREE:
        if client is None:
            raise ValueError(f"the {config.arm} arm needs an LLM client")
        return _hybrid_arm(ir, config, client, budgets, max_output_tokens, pricing, stage)
    if client is None:
        raise ValueError(f"the {config.arm} arm needs an LLM client")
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
        with stage("verify"):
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
    client: LlmClient | None,
    *,
    budgets: tuple[BudgetGuard, ...] = (),
) -> ExtractionResult:
    """The `ExtractionResult` of one arm on one package."""
    return execute_arm(ir, config, client, budgets=budgets).result
