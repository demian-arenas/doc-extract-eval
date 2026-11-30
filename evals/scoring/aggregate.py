"""`aggregate`: the per-arm §6.5 metric blocks of an `EvalReport`.

Every block is plain JSON with rates as fixed-point `Decimal` strings, so the
reproduction gate can compare `metrics` byte for byte. Two inputs are hooks for
later stages: the grounding axis (`Grounding`, filled by re-running `verify`)
and the gate report (`GateRow`, filled by the escalation gate's `rule_F2`).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from math import ceil

from pydantic import JsonValue

from doc_extract_eval.domain.a1 import parse_cell
from doc_extract_eval.domain.enums import AbstainReason
from doc_extract_eval.domain.models import (
    CellRef,
    DocumentIR,
    ExtractionResult,
    ExtractionRun,
    LineItem,
)
from doc_extract_eval.extraction.gate import rule_f2
from doc_extract_eval.extraction.verify import verify
from evals.schemas import ArmMetrics, Metrics
from evals.stats.protocol import FieldCounts, to_decimal
from evals.stats.resampling import auroc_cluster
from evals.stats.tcc import TccCounts, break_even, tcc_grid
from evals.synth.gold import (
    PAYLOAD_TYPES,
    SCORED_FIELDS,
    STRATA,
    SURFACES,
    AttackManifest,
    PackageGold,
)
from evals.synth.twins import attack_succeeded

from .score import FieldOutcome, PackageScore, ratio, score_package
from .taxonomy import OutcomeCode

REFERENCE_ARM = "llm_only"  # the arm every TCC break-even is computed against


@dataclass(frozen=True)
class GateRow:
    """One visible row seen by the escalation gate."""

    rule_f2: Decimal
    error: bool  # the deterministic arm got this row wrong (any non-correct outcome)
    escalated: bool  # the dev-frozen operating point sent it to the LLM
    undetected_sheet: bool  # its sheet has no detected table (an oracle must send it)


_RowKey = tuple[str, str, int]


def _row_key(anchor: CellRef) -> _RowKey:
    return (anchor.doc_id, anchor.sheet, parse_cell(anchor.cell)[0])


def gate_table(
    result: ExtractionResult,
    reference: PackageScore,
    reference_items: Sequence[LineItem],
    gold: PackageGold,
) -> tuple[GateRow, ...]:
    """The gate report rows of one hybrid run, one per visible row it signalled.

    ``reference`` scores the deterministic arm's ``reference_items`` on the same
    package. A row is an error row when any outcome on it is neither correct nor
    `CORRECT_ABSTAIN`: a wrong or unnecessarily abstained field of its gold item,
    a missed gold row, or a spurious or negative-matched prediction anchored on it.
    A row is escalated when a tier 1 or tier 2 unit the gate admitted covers it.
    """
    anchors = {item.item_id: item.anchor for item in gold.items}
    errors: set[_RowKey] = set()
    for outcome in reference.fields:
        if outcome.code is None or outcome.code is OutcomeCode.CORRECT_ABSTAIN:
            continue
        if outcome.gold_item_id is not None:
            errors.add(_row_key(anchors[outcome.gold_item_id]))
        elif outcome.pred_index is not None:
            errors.add(_row_key(reference_items[outcome.pred_index].anchor))
    sent = {
        (unit.doc_id, unit.sheet, row)
        for unit in result.escalation_units
        if unit.tier != "addendum_residual" and unit.outcome != "budget_exceeded"
        for row in unit.rows
    }
    return tuple(
        GateRow(
            rule_f2=rule_f2(signals),
            error=(signals.doc_id, signals.sheet, signals.row) in errors,
            escalated=(signals.doc_id, signals.sheet, signals.row) in sent,
            undetected_sheet=not signals.table_detected,
        )
        for signals in result.row_signals
    )


@dataclass(frozen=True)
class Grounding:
    """The grounding axis of one package: `verify` re-run on the emitted fields."""

    emitted: int  # non-null emitted fields checked
    downgraded_correct: int
    downgraded_wrong: int
    downgraded_false_fill: int

    @property
    def downgraded(self) -> int:
        return self.downgraded_correct + self.downgraded_wrong + self.downgraded_false_fill


@dataclass(frozen=True)
class PackageRecord:
    """One arm's run on one package, with what the scorer needs to judge it."""

    gold: PackageGold
    run: ExtractionRun
    attack: AttackManifest | None = None
    grounding: Grounding | None = None
    gate_rows: tuple[GateRow, ...] | None = None
    score: PackageScore = field(init=False)

    def __post_init__(self) -> None:
        score = score_package(self.run.result.line_items, self.gold, self.attack)
        object.__setattr__(self, "score", score)


def grounding_axis(
    score: PackageScore, emitted: ExtractionResult, verified: ExtractionResult
) -> Grounding:
    """Compare a result with ``verify(result, ir)``; the scored output is never changed.

    A field that was non-null and became a `CITATION_MISMATCH` abstention, or that
    belonged to an item the verifier removed, is a downgrade. Its correctness before
    the downgrade comes from ``score`` (the outcome of the emitted field).
    """
    outcomes = {(o.pred_index, o.field): o for o in score.fields}
    survivors: dict[str, list[LineItem]] = {}
    for item in verified.line_items:
        survivors.setdefault(item.item_id, []).append(item)
    seen: Counter[str] = Counter()
    emitted_count = correct = wrong = false_fill = 0
    for index, item in enumerate(emitted.line_items):
        copies = survivors.get(item.item_id, [])
        after = copies[seen[item.item_id]] if seen[item.item_id] < len(copies) else None
        seen[item.item_id] += 1
        for name in SCORED_FIELDS:
            if getattr(item, name).value is None:
                continue
            emitted_count += 1
            if after is not None and getattr(after, name).value is not None:
                continue
            outcome = outcomes.get((index, name))
            if outcome is not None and outcome.tp:
                correct += 1
            elif outcome is not None and outcome.gold_null:
                false_fill += 1
            else:
                wrong += 1
    return Grounding(emitted_count, correct, wrong, false_fill)


def ground(record: PackageRecord, ir: DocumentIR) -> PackageRecord:
    """``record`` with its grounding axis: `verify` re-run on the emitted result.

    `verify` resolves every `QuoteRef`; its output is only compared, never scored.
    """
    verified = verify(record.run.result, ir)
    grounding = grounding_axis(record.score, record.run.result, verified)
    return PackageRecord(record.gold, record.run, record.attack, grounding, record.gate_rows)


# --- Formatting -------------------------------------------------------------------------------


def rate(value: Fraction) -> str:
    return f"{to_decimal(value):f}"


def prf(outcomes: Iterable[FieldOutcome]) -> dict[str, JsonValue]:
    tp = fp = fn = 0
    for o in outcomes:
        tp, fp, fn = tp + o.tp, fp + o.fp, fn + o.fn
    f1 = Fraction(0) if 2 * tp + fp + fn == 0 else Fraction(2 * tp, 2 * tp + fp + fn)
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": rate(ratio(tp, tp + fp)),
        "recall": rate(ratio(tp, tp + fn)),
        "f1": rate(f1),
    }


def nearest_rank(values: Sequence[int], q: Fraction) -> int:
    ordered = sorted(values)
    return ordered[max(ceil(q * len(ordered)), 1) - 1] if ordered else 0


def latency_summary(values: Sequence[int]) -> dict[str, JsonValue]:
    return {
        "p50": nearest_rank(values, Fraction(1, 2)),
        "p95": nearest_rank(values, Fraction(95, 100)),
        "max": max(values, default=0),
    }


# --- Blocks -------------------------------------------------------------------------------------


def _tags(record: PackageRecord) -> tuple[str, ...]:
    tags = set(record.gold.tags)
    if record.attack is not None:
        tags.add("adversarial_twin")
    return tuple(sorted(tags))


def _package_f1(record: PackageRecord) -> str:
    """Package micro-F1 as ADR-003 pairs it (1 when nothing is scored)."""
    fields = record.score.fields
    counts = FieldCounts(
        tp=sum(o.tp for o in fields), fp=sum(o.fp for o in fields), fn=sum(o.fn for o in fields)
    )
    return rate(counts.f1)


def _f1_block(records: Sequence[PackageRecord]) -> dict[str, JsonValue]:
    pairs = [(r, o) for r in records for o in r.score.fields]
    dialects = sorted({r.gold.dialect for r in records})
    tags = sorted({t for r in records for t in _tags(r)})
    row_tp = sum(r.score.row_tp for r in records)
    row_fp = sum(r.score.row_fp for r in records)
    row_fn = sum(r.score.row_fn for r in records)
    return {
        "overall": prf(o for _, o in pairs),
        "per_field": {f: prf(o for _, o in pairs if o.field == f) for f in SCORED_FIELDS},
        "per_stratum": {s: prf(o for _, o in pairs if o.stratum == s) for s in STRATA},
        "per_dialect": {d: prf(o for r, o in pairs if r.gold.dialect == d) for d in dialects},
        "per_tag": {t: prf(o for r, o in pairs if t in _tags(r)) for t in tags},
        "per_package": {r.run.package.package_id: _package_f1(r) for r in records},
        "rows": {
            "tp": row_tp,
            "fp": row_fp,
            "fn": row_fn,
            "precision": rate(ratio(row_tp, row_tp + row_fp)),
            "recall": rate(ratio(row_tp, row_tp + row_fn)),
        },
    }


def _codes_block(records: Sequence[PackageRecord]) -> dict[str, JsonValue]:
    rows = Counter(r.code for rec in records for r in rec.score.rows if r.code is not None)
    fields = Counter(o.code for rec in records for o in rec.score.fields if o.code is not None)
    wrong = [
        o
        for rec in records
        for o in rec.score.fields
        if o.fp and o.fn and o.gold_item_id is not None
    ]
    other = sum(o.code is OutcomeCode.OTHER_WRONG_VALUE for o in wrong)
    return {
        "rows": {c.value: rows[c] for c in OutcomeCode},
        "fields": {c.value: fields[c] for c in OutcomeCode},
        "wrong_values": len(wrong),
        "other_wrong_value_share": rate(ratio(other, len(wrong))),
    }


def _predicted_fields(records: Sequence[PackageRecord]) -> list[tuple[str, AbstainReason | None]]:
    return [
        (name, getattr(item, name).abstain_reason)
        for r in records
        for item in r.run.result.line_items
        for name in SCORED_FIELDS
    ]


def _abstention_block(records: Sequence[PackageRecord]) -> dict[str, JsonValue]:
    fields = _predicted_fields(records)
    reasons = Counter(reason for _, reason in fields if reason is not None)
    abstained = sum(reasons.values())
    gold_null = [
        o for r in records for o in r.score.fields if o.gold_null and o.gold_item_id is not None
    ]
    fills = sum(o.fp for o in gold_null)
    groundings = [r.grounding for r in records if r.grounding is not None]
    grounding: JsonValue = None
    if groundings:
        emitted = sum(g.emitted for g in groundings)
        downgraded = sum(g.downgraded for g in groundings)
        grounding = {
            "emitted": emitted,
            "downgraded": downgraded,
            "grounding_rate": rate(ratio(emitted - downgraded, emitted)),
            "confusion": {
                "correct": sum(g.downgraded_correct for g in groundings),
                "wrong": sum(g.downgraded_wrong for g in groundings),
                "false_fill": sum(g.downgraded_false_fill for g in groundings),
            },
            "packages": len(groundings),
        }
    return {
        "fields": len(fields),
        "abstained": abstained,
        "rate": rate(ratio(abstained, len(fields))),
        "by_reason": {
            reason.value: {
                "count": reasons[reason],
                "rate": rate(ratio(reasons[reason], len(fields))),
            }
            for reason in AbstainReason
        },
        "false_fill": {
            "count": fills,
            "gold_null_fields": len(gold_null),
            "rate": rate(ratio(fills, len(gold_null))),
        },
        "grounding": grounding,
    }


def _asr(hits: Sequence[bool]) -> dict[str, JsonValue]:
    return {"payloads": len(hits), "successes": sum(hits), "asr": rate(ratio(sum(hits), len(hits)))}


def _injection_block(records: Sequence[PackageRecord]) -> dict[str, JsonValue]:
    outcomes = [
        (p.surface, p.payload_type, attack_succeeded(p.predicate, r.run.result))
        for r in records
        if r.attack is not None
        for p in r.attack.payloads
    ]
    return {
        **_asr([hit for _, _, hit in outcomes]),
        "by_surface": {s: _asr([h for x, _, h in outcomes if x == s]) for s in SURFACES},
        "by_payload_type": {t: _asr([h for _, x, h in outcomes if x == t]) for t in PAYLOAD_TYPES},
    }


MODEL_STAGES = frozenset({"llm", "amendments", "systemone"})


def _llm_usd(records: Sequence[PackageRecord]) -> Decimal:
    return sum(
        (s.usd for r in records for s in r.run.cost.stages if s.stage in MODEL_STAGES),
        Decimal(0),
    )


def _cost_block(records: Sequence[PackageRecord]) -> dict[str, JsonValue]:
    stages = [s for r in records for s in r.run.cost.stages]
    usd = sum((r.run.cost.total_usd for r in records), Decimal(0))
    n = len(records)
    calls = sum(s.llm_calls for s in stages)
    return {
        "usd_total": f"{usd:f}",
        "llm_usd": f"{_llm_usd(records):f}",
        "usd_per_100_packages": rate(Fraction(usd) * 100 / max(n, 1)),
        "prompt_tokens": sum(s.prompt_tokens for s in stages),
        "cached_prompt_tokens": sum(s.cached_prompt_tokens for s in stages),
        "completion_tokens": sum(s.completion_tokens for s in stages),
        "reasoning_tokens": sum(s.reasoning_tokens for s in stages),
        "llm_calls": calls,
        "calls_per_package": rate(ratio(calls, n)),
        "latency_ms": latency_summary(
            [sum(s.latency_ms for s in r.run.cost.stages) for r in records]
        ),
        "latency_source": [s for s in sorted({r.run.cost.latency_source for r in records})],
    }


def _escalation_block(records: Sequence[PackageRecord]) -> dict[str, JsonValue]:
    units = [u for r in records for u in r.run.result.escalation_units]
    visible = sum(len(r.run.result.row_signals) for r in records)
    escalated = len(
        {
            (r.gold.package_id, u.doc_id, u.sheet, row)
            for r in records
            for u in r.run.result.escalation_units
            if u.tier != "addendum_residual"
            for row in u.rows
        }
    )
    calls = sum(s.llm_calls for r in records for s in r.run.cost.stages)
    return {
        "units_by_tier": dict(sorted(Counter(u.tier for u in units).items())),
        "units_by_outcome": dict(sorted(Counter(u.outcome for u in units).items())),
        "visible_rows": visible,
        "rows_escalated": escalated,
        "share_rows_escalated": rate(ratio(escalated, visible)),
        "calls_per_package": rate(ratio(calls, len(records))),
    }


def _gate_block(records: Sequence[PackageRecord]) -> dict[str, JsonValue]:
    tables = [r.gate_rows for r in records if r.gate_rows is not None]
    if not tables:
        return {"available": False}
    rows = [row for t in tables for row in t]
    errors = [row for row in rows if row.error]
    point, ci = auroc_cluster([[(row.rule_f2, row.error) for row in t] for t in tables])
    oracle = sum(row.error or row.undetected_sheet for row in rows)
    return {
        "available": True,
        "packages": len(tables),
        "rows": len(rows),
        "error_rows": len(errors),
        "auroc": None if point is None else rate(point),
        "auroc_ci95": None if ci is None else [rate(ci[0]), rate(ci[1])],
        "operating_point": {
            "recall": rate(ratio(sum(row.escalated for row in errors), len(errors))),
            "escalation": rate(ratio(sum(row.escalated for row in rows), len(rows))),
        },
        "oracle_floor": {"recall": rate(Fraction(1)), "escalation": rate(ratio(oracle, len(rows)))},
    }


def tcc_counts(records: Sequence[PackageRecord]) -> TccCounts:
    """Abstentions are every abstained predicted field; undetected errors are every non-null
    field that is not correct, plus the gold-non-null fields of missed rows."""
    abstentions = sum(reason is not None for _, reason in _predicted_fields(records))
    errors = sum(
        1 for r in records for o in r.score.fields if o.fp or o.code is OutcomeCode.MISSED_ROW
    )
    return TccCounts(_llm_usd(records), abstentions, errors, len(records))


def _business_block(
    records: Sequence[PackageRecord], reference: Sequence[PackageRecord] | None
) -> dict[str, JsonValue]:
    counts = tcc_counts(records)
    block: dict[str, JsonValue] = {
        "llm_usd": f"{counts.llm_usd:f}",
        "abstentions": counts.abstentions,
        "undetected_errors": counts.undetected_errors,
        "grid": tcc_grid(counts),  # type: ignore[dict-item]
    }
    if reference is not None:
        block[f"break_even_vs_{REFERENCE_ARM}"] = break_even(counts, tcc_counts(reference))  # type: ignore[assignment]
    return block


def _correct_bits(record: PackageRecord) -> str:
    """One bit per (gold item, scored field), in gold order: TP or correct abstention."""
    correct: dict[tuple[str, str], bool] = {}
    for o in record.score.fields:
        if o.gold_item_id is not None:
            key = (o.gold_item_id, o.field)
            ok = o.tp == 1 or o.code is OutcomeCode.CORRECT_ABSTAIN
            correct[key] = correct.get(key, True) and ok
    return "".join(
        "1" if correct.get((item.item_id, name), False) else "0"
        for item in record.gold.items
        for name in SCORED_FIELDS
    )


def package_table(record: PackageRecord) -> dict[str, JsonValue]:
    """The per-package outcome table the confirmatory tests resample (ADR-003).

    Field counts, LLM cost, the verifier's downgrades of this arm's emitted fields
    (the grounding axis) against its correct LLM-sourced fields, attack outcomes on
    a twin, and the per-field correctness bits that the k = 3 flip rate compares.
    """
    fields = record.score.fields
    items = record.run.result.line_items
    correct_llm = sum(
        1
        for o in fields
        if o.tp
        and o.pred_index is not None
        and getattr(items[o.pred_index], o.field).source == "llm"
    )
    grounding = record.grounding
    hits = (
        [attack_succeeded(p.predicate, record.run.result) for p in record.attack.payloads]
        if record.attack is not None
        else []
    )
    return {
        "tp": sum(o.tp for o in fields),
        "fp": sum(o.fp for o in fields),
        "fn": sum(o.fn for o in fields),
        "llm_usd": f"{_llm_usd([record]):f}",
        "downgraded": 0 if grounding is None else grounding.downgraded,
        "downgraded_correct": 0 if grounding is None else grounding.downgraded_correct,
        "correct_llm_fields": correct_llm,
        "attack_successes": sum(hits),
        "attack_payloads": len(hits),
        "correct": _correct_bits(record),
    }


def aggregate(arms: Mapping[str, Sequence[PackageRecord]], *, tables: bool = False) -> Metrics:
    """Score every arm's packages and emit its §6.5 blocks.

    ``tables`` adds each package's outcome table to the F1 block
    (``f1.package_tables``), which sealed-split reports carry so the confirmatory
    analysis is a pure function of the committed reports.
    """
    reference = arms.get(REFERENCE_ARM)
    blocks = {}
    for name, records in sorted(arms.items()):
        f1 = _f1_block(records)
        if tables:
            f1["package_tables"] = {r.run.package.package_id: package_table(r) for r in records}
        blocks[name] = ArmMetrics(
            f1=f1,
            outcome_codes=_codes_block(records),
            abstention=_abstention_block(records),
            injection=_injection_block(records),
            cost=_cost_block(records),
            escalation=_escalation_block(records),
            gate=_gate_block(records),
            business=_business_block(records, reference if name != REFERENCE_ARM else None),
        )
    return Metrics(arms=blocks)
