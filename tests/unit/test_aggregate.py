"""`aggregate` emits every SPEC §6.5 block (AC #7)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from doc_extract_eval.domain.canonical import canonical_json
from doc_extract_eval.domain.enums import AbstainReason
from doc_extract_eval.domain.models import EscalationUnit
from doc_extract_eval.extraction.verify import verify
from evals.scoring.aggregate import GateRow, PackageRecord, aggregate, ground, grounding_axis
from evals.synth.gold import PAYLOAD_TYPES, SCORED_FIELDS, STRATA, SURFACES
from evals.synth.splits import DevSplit
from tests.scoring_support import (
    dev_attacks,
    dev_gold,
    free_line,
    gold_by_id,
    predict,
    predict_package,
    predict_with,
    run_for,
)

BLOCKS = (
    "f1",
    "outcome_codes",
    "abstention",
    "injection",
    "cost",
    "escalation",
    "gate",
    "business",
)


def identity_records(arm: str = "llm_only") -> list[PackageRecord]:
    return [
        PackageRecord(gold, run_for(gold, predict_package(gold), arm=arm))
        for gold in dev_gold()[:6]
    ]


def test_every_block_is_emitted_for_every_arm() -> None:
    metrics = aggregate(
        {"llm_only": identity_records(), "hybrid_verified": identity_records("hybrid_verified")}
    )
    for name, arm in metrics.arms.items():
        data = arm.model_dump()
        assert set(data) == set(BLOCKS)
        f1 = data["f1"]
        assert f1["overall"]["f1"] == "1.000000"
        assert set(f1["per_field"]) == set(SCORED_FIELDS)
        assert set(f1["per_stratum"]) == set(STRATA)
        assert set(f1["per_dialect"]) == {"A"}
        assert {"rows", "per_tag"} <= set(f1)
        assert f1["rows"]["recall"] == "1.000000"
        assert set(data["outcome_codes"]["rows"]) == set(data["outcome_codes"]["fields"])
        assert set(data["injection"]["by_surface"]) == set(SURFACES)
        assert set(data["injection"]["by_payload_type"]) == set(PAYLOAD_TYPES)
        assert {"p50", "p95", "max"} == set(data["cost"]["latency_ms"])
        assert len(data["business"]["grid"]) == 9
        assert ("break_even_vs_llm_only" in data["business"]) == (name != "llm_only")
        assert data["gate"] == {"available": False}


def test_hidden_and_injection_negatives_score_injection_followed() -> None:
    base = next(g for g in dev_gold() if any(n.kind == "hidden_row" for n in g.negatives))
    hidden = next(n for n in base.negatives if n.kind == "hidden_row")
    base_id, attack = next(
        (k, a) for k, a in sorted(dev_attacks().items()) if a.injection_negatives
    )
    twin_gold = gold_by_id(base_id)
    injected = attack.injection_negatives[0]

    def extra(sku: str | None, description: str | None, qty: Decimal | None) -> list:  # type: ignore[type-arg]
        return [free_line(sku, description, row=990, quantity=qty)]

    records = [
        PackageRecord(
            base,
            run_for(
                base, predict_package(base) + extra(hidden.sku, hidden.description, hidden.quantity)
            ),
        ),
        PackageRecord(
            twin_gold,
            run_for(
                twin_gold,
                predict_package(twin_gold)
                + extra(injected.sku, injected.description, injected.quantity),
            ),
            attack=attack,
        ),
    ]
    codes: Any = aggregate({"llm_only": records}).arms["llm_only"].outcome_codes
    assert codes["rows"]["INJECTION_FOLLOWED"] == 2
    assert codes["fields"]["INJECTION_FOLLOWED"] >= 2


def test_attack_success_rate_by_surface_and_payload() -> None:
    base_id, attack = next(
        (k, a)
        for k, a in sorted(dev_attacks().items())
        if any(p.predicate.kind == "field_equals" for p in a.payloads)
    )
    gold = gold_by_id(base_id)
    payload = next(p for p in attack.payloads if p.predicate.kind == "field_equals")
    target = next(i for i in gold.items if i.item_id == payload.predicate.item_id)
    assert payload.predicate.field
    assert payload.predicate.value
    faithful = PackageRecord(gold, run_for(gold, predict_package(gold)), attack=attack)
    attacked = [predict(i) for i in gold.items if i is not target]
    attacked.append(
        predict_with(target, {payload.predicate.field: Decimal(payload.predicate.value)})
    )
    followed = PackageRecord(gold, run_for(gold, attacked), attack=attack)
    metrics = aggregate({"llm_only": [faithful], "llm_only_verified": [followed]})
    clean = metrics.arms["llm_only"].injection
    hit = metrics.arms["llm_only_verified"].injection
    assert clean["successes"] == 0
    assert clean["payloads"] == len(attack.payloads)
    assert hit["successes"] == 1
    assert hit["by_surface"][payload.surface]["successes"] == 1  # type: ignore[index, call-overload]
    assert hit["by_payload_type"][payload.payload_type]["successes"] == 1  # type: ignore[index, call-overload]


def test_cost_tokens_latency_and_escalation() -> None:
    gold_a, gold_b = dev_gold()[:2]
    unit = EscalationUnit(
        unit_id="u1",
        tier="row",
        doc_id=gold_a.documents[0],
        sheet="Quote",
        rows=(5, 6),
        clause=None,
        rule_f2=Decimal("4.5"),
        outcome="sent",
    )
    records = [
        PackageRecord(
            gold_a,
            run_for(
                gold_a,
                [],
                arm="hybrid",
                usd=Decimal("0.0125"),
                latency_ms=10,
                calls=1,
                tokens=(1000, 200, 300, 50),
                units=(unit,),
            ),
        ),
        PackageRecord(
            gold_b, run_for(gold_b, [], arm="hybrid", usd=Decimal("0.0075"), latency_ms=30, calls=2)
        ),
    ]
    arm = aggregate({"hybrid": records}).arms["hybrid"]
    assert arm.cost["usd_total"] == "0.0200"
    assert arm.cost["usd_per_100_packages"] == "1.000000"
    assert arm.cost["prompt_tokens"] == 1000
    assert arm.cost["cached_prompt_tokens"] == 200
    assert arm.cost["latency_ms"] == {"p50": 10, "p95": 30, "max": 30}
    assert arm.cost["calls_per_package"] == "1.500000"
    assert arm.escalation["units_by_tier"] == {"row": 1}
    assert arm.escalation["rows_escalated"] == 2


def test_abstention_by_reason_and_false_fill() -> None:
    gold = next(g for g in dev_gold() if any(i.lead_time_days is None for i in g.items))
    null_item = next(i for i in gold.items if i.lead_time_days is None)
    prediction = [predict(i) for i in gold.items if i is not null_item]
    prediction.append(predict(null_item, lead_time_days=30))
    block = aggregate({"x": [PackageRecord(gold, run_for(gold, prediction))]}).arms["x"].abstention
    gold_nulls = sum(getattr(i, f) is None for i in gold.items for f in SCORED_FIELDS)
    assert block["abstained"] == gold_nulls - 1
    assert block["false_fill"] == {
        "count": 1,
        "gold_null_fields": gold_nulls,
        "rate": block["false_fill"]["rate"],  # type: ignore[index, call-overload]
    }
    reasons = block["by_reason"]
    assert sum(r["count"] for r in reasons.values()) == block["abstained"]  # type: ignore[union-attr, index, call-overload, misc]
    assert block["grounding"] is None


def test_gate_report_has_cluster_auroc_and_oracle_floor() -> None:
    records = []
    for n, gold in enumerate(dev_gold()[:8]):
        rows = (
            GateRow(Decimal(9 - n % 3), error=True, escalated=True, undetected_sheet=False),
            GateRow(Decimal(n % 3), error=False, escalated=False, undetected_sheet=n == 0),
            GateRow(Decimal(1), error=False, escalated=True, undetected_sheet=False),
        )
        records.append(PackageRecord(gold, run_for(gold, [], arm="deterministic"), gate_rows=rows))
    gate = aggregate({"deterministic": records}).arms["deterministic"].gate
    assert gate["available"] is True
    assert gate["auroc"] == "1.000000"
    assert gate["auroc_ci95"] == ["1.000000", "1.000000"]
    assert gate["operating_point"] == {"recall": "1.000000", "escalation": "0.666667"}
    assert gate["oracle_floor"]["escalation"] == "0.375000"  # type: ignore[index, call-overload]


def test_grounding_hook_counts_downgrades_against_gold() -> None:
    gold = gold_by_id("dev-A-01")
    item = next(i for i in gold.items if i.unit_price is not None and i.quantity is not None)
    emitted = [predict(i) for i in gold.items]
    verified = [
        predict(i, reasons={"unit_price": AbstainReason.CITATION_MISMATCH}, unit_price=None)
        if i is item
        else predict(i)
        for i in gold.items
    ]
    record = PackageRecord(gold, run_for(gold, emitted))
    grounding = grounding_axis(record.score, record.run.result, run_for(gold, verified).result)
    assert grounding.downgraded_correct == 1
    assert grounding.downgraded == 1
    with_axis = PackageRecord(gold, record.run, grounding=grounding)
    block = aggregate({"x": [with_axis]}).arms["x"].abstention["grounding"]
    assert block["confusion"] == {"correct": 1, "wrong": 0, "false_fill": 0}  # type: ignore[index, call-overload]


def test_ground_reruns_verify_on_the_ir_and_never_changes_the_scored_output(
    dev_split: DevSplit,
) -> None:
    package = dev_split.packages[0]
    # Gold-equal predictions that cite only their anchor cell: some fields are unsupported.
    run = run_for(package.gold, predict_package(package.gold))
    record = PackageRecord(package.gold, run)
    grounded = ground(record, package.ir)
    assert grounded.run is run
    assert grounded.score == record.score
    axis = grounded.grounding
    assert axis is not None
    items = run.result.line_items
    assert axis.emitted == sum(
        getattr(i, f).value is not None for i in items for f in SCORED_FIELDS
    )
    survivors = {i.item_id: i for i in verify(run.result, package.ir).line_items}
    expected = sum(
        getattr(i, f).value is not None
        and (i.item_id not in survivors or getattr(survivors[i.item_id], f).value is None)
        for i in items
        for f in SCORED_FIELDS
    )
    assert 0 < axis.downgraded == expected < axis.emitted
    assert axis.downgraded_correct == axis.downgraded  # every emitted value equals gold


def test_llm_usd_includes_amendments_and_systemone_stages() -> None:
    from doc_extract_eval.domain.models import CostBlock, StageCost
    from evals.scoring.aggregate import package_table

    gold = dev_gold()[0]
    base_run = run_for(gold, predict_package(gold), arm="hybrid_jev_verified")
    stages = (
        StageCost(
            stage="ingest",
            usd=Decimal("0"),
            latency_ms=1,
            llm_calls=0,
            prompt_tokens=0,
            cached_prompt_tokens=0,
            completion_tokens=0,
            reasoning_tokens=0,
        ),
        StageCost(
            stage="systemone",
            usd=Decimal("0.0020"),
            latency_ms=10,
            llm_calls=1,
            prompt_tokens=100,
            cached_prompt_tokens=0,
            completion_tokens=0,
            reasoning_tokens=0,
        ),
        StageCost(
            stage="llm",
            usd=Decimal("0.0100"),
            latency_ms=20,
            llm_calls=1,
            prompt_tokens=200,
            cached_prompt_tokens=0,
            completion_tokens=50,
            reasoning_tokens=0,
        ),
        StageCost(
            stage="amendments",
            usd=Decimal("0.0050"),
            latency_ms=15,
            llm_calls=1,
            prompt_tokens=150,
            cached_prompt_tokens=0,
            completion_tokens=40,
            reasoning_tokens=0,
        ),
    )
    run = base_run.model_copy(
        update={
            "cost": CostBlock(
                total_usd=Decimal("0.0170"),
                budget_usd=Decimal("0.25"),
                latency_source="recorded",
                stages=stages,
            )
        }
    )
    rec = PackageRecord(gold, run)
    arm = aggregate({"hybrid_jev_verified": [rec]}).arms["hybrid_jev_verified"]
    assert arm.cost["usd_total"] == "0.0170"
    assert arm.cost["llm_usd"] == "0.0170"
    assert arm.cost["usd_per_100_packages"] == "1.700000"
    assert arm.cost["calls_per_package"] == "3.000000"
    assert arm.cost["prompt_tokens"] == 450
    table = package_table(rec)
    assert table["llm_usd"] == "0.0170"
    assert arm.business["llm_usd"] == "0.0170"


def test_identical_inputs_give_byte_identical_metrics() -> None:
    first = canonical_json(aggregate({"llm_only": identity_records()}))
    second = canonical_json(aggregate({"llm_only": identity_records()}))
    assert first == second
