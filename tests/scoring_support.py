"""Builders shared by the scorer and statistics tests.

Predictions are built from committed dev gold, so every case runs on the real
answer key. A prediction here is a scorer input, not a model answer.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any

from doc_extract_eval.domain.canonical import sha256_hex
from doc_extract_eval.domain.enums import AbstainReason
from doc_extract_eval.domain.models import (
    WORKBOOK_MEDIA_TYPE,
    CellRef,
    CostBlock,
    DocumentRef,
    EscalationUnit,
    ExtractionResult,
    ExtractionRun,
    LineItem,
    PackageRef,
    RunConfig,
    StageCost,
    item_id_for,
    run_id_for,
)
from evals.synth.gold import SCORED_FIELDS, AttackManifest, GoldLineItem, PackageGold

GOLD_DIR = Path(__file__).resolve().parents[1] / "data" / "synthetic" / "gold" / "dev"


@cache
def dev_gold() -> tuple[PackageGold, ...]:
    return tuple(
        PackageGold.model_validate(json.loads(path.read_text(encoding="utf-8")))
        for path in sorted(GOLD_DIR.glob("dev-*.json"))
    )


@cache
def dev_attacks() -> dict[str, AttackManifest]:
    attacks = (
        AttackManifest.model_validate(json.loads(path.read_text(encoding="utf-8")))
        for path in sorted((GOLD_DIR / "twins").glob("*.json"))
    )
    return {a.base_package_id: a for a in attacks}


def gold_by_id(package_id: str) -> PackageGold:
    return next(g for g in dev_gold() if g.package_id == package_id)


def field(
    value: Any, reason: AbstainReason | None = None, *, anchor: CellRef, proposed: Any = None
) -> dict[str, Any]:
    """`FieldValue` data: a cited value, or an abstention with its reason.

    A `CITATION_MISMATCH` abstention keeps ``proposed`` as its downgraded claim.
    """
    if value is None:
        downgraded = reason is AbstainReason.CITATION_MISMATCH and proposed is not None
        return {
            "value": None,
            "status": "abstained",
            "source": "llm" if downgraded else "deterministic",
            "evidence": (anchor,) if downgraded else (),
            "derivation": None,
            "abstain_reason": reason or AbstainReason.NOT_IN_SOURCE,
            "proposed_value": proposed if downgraded else None,
        }
    return {
        "value": value,
        "status": "extracted",
        "source": "llm",
        "evidence": (anchor,),
        "derivation": None,
        "abstain_reason": None,
        "proposed_value": None,
    }


def predict(
    item: GoldLineItem,
    anchor: CellRef | None = None,
    reasons: dict[str, AbstainReason] | None = None,
    **overrides: Any,
) -> LineItem:
    """A prediction equal to gold, with selected fields overridden (None = abstained)."""
    anchor = anchor or item.anchor
    line_no = overrides.pop("line_no", item.line_no)
    values: dict[str, Any] = {name: getattr(item, name) for name in SCORED_FIELDS}
    values["description"] = item.description
    values.update(overrides)
    reasons = {**{str(k): v for k, v in item.null_reasons.items()}, **(reasons or {})}
    fields = {
        name: field(values[name], reasons.get(name), anchor=anchor, proposed=getattr(item, name))
        for name in ("description", *SCORED_FIELDS)
    }
    return LineItem.model_validate(
        {
            "item_id": item_id_for(anchor),
            "anchor": anchor,
            "line_no": line_no,
            "amendments_applied": (),
            **fields,
        }
    )


def predict_with(
    item: GoldLineItem,
    overrides: Mapping[str, Any],
    *,
    anchor: CellRef | None = None,
    reasons: Mapping[str, AbstainReason] | None = None,
) -> LineItem:
    """`predict` with field overrides named at run time."""
    return predict(item, anchor, dict(reasons or {}), **overrides)


def predict_package(gold: PackageGold) -> list[LineItem]:
    return [predict(item) for item in gold.items]


def free_line(
    sku: str | None,
    description: str | None,
    *,
    row: int = 900,
    quantity: Decimal | None = Decimal(1),
    unit_price: Decimal | None = Decimal("1.00"),
    line_no: str | None = None,
) -> LineItem:
    """A prediction not built from a gold item (for example a subtotal or an invented row)."""
    anchor = CellRef(doc_id="quote.xlsx", sheet="Quote", cell=f"C{row}")
    nulls: dict[str, Any] = dict.fromkeys(SCORED_FIELDS)
    nulls.update(sku=sku, quantity=quantity, unit_price=unit_price)
    return LineItem.model_validate(
        {
            "item_id": item_id_for(anchor),
            "anchor": anchor,
            "line_no": line_no,
            "amendments_applied": (),
            "description": field(description, anchor=anchor),
            **{name: field(nulls[name], anchor=anchor) for name in SCORED_FIELDS},
        }
    )


FIXTURE_SHA = sha256_hex(b"test fixture")
RULE_FREE = {"llm_only", "llm_only_verified"}


def run_for(
    gold: PackageGold,
    items: list[LineItem],
    *,
    arm: str = "llm_only",
    usd: Decimal = Decimal(0),
    latency_ms: int = 0,
    calls: int = 0,
    tokens: tuple[int, int, int, int] = (0, 0, 0, 0),
    units: tuple[EscalationUnit, ...] = (),
) -> ExtractionRun:
    """Wrap scorer input line items in a run record (cost and escalation only; no model output)."""
    deterministic = arm == "deterministic"
    llm_sha = None if deterministic else FIXTURE_SHA
    rules_sha = None if arm in RULE_FREE else FIXTURE_SHA
    config = RunConfig(
        arm=arm,  # type: ignore[arg-type]
        provider_mode="deterministic" if deterministic else "replay",
        model_requested=None if deterministic else "fixture-model",
        framing="delimited",
        hidden_rendering="omit",
        budget_usd=Decimal(1),
        repeat_index=0,
        limits_sha=FIXTURE_SHA,
        rules_sha=rules_sha,
        gate_config_sha=rules_sha,
        prompt_sha=llm_sha,
        schema_sha=llm_sha,
        pricing_sha=llm_sha,
    )
    prompt, cached, completion, reasoning = tokens
    stage = StageCost(
        stage="deterministic" if deterministic else "llm",
        latency_ms=latency_ms,
        llm_calls=calls,
        prompt_tokens=prompt,
        cached_prompt_tokens=cached,
        completion_tokens=completion,
        reasoning_tokens=reasoning,
        usd=usd,
    )
    return ExtractionRun(
        run_id=run_id_for(gold.semantic_sha256, config),
        created_at="2026-11-28T00:00:00Z",  # type: ignore[arg-type]
        package=PackageRef(
            package_id=gold.package_id,
            documents=(
                DocumentRef.model_validate(
                    {
                        "doc_id": gold.documents[0],
                        "media_type": WORKBOOK_MEDIA_TYPE,
                        "byte_sha256": FIXTURE_SHA,
                    }
                ),
            ),
            semantic_sha256=gold.semantic_sha256,
        ),
        config=config,
        status="succeeded",
        result=ExtractionResult(
            line_items=tuple(items),
            amendments=(),
            unconsumed_clauses=(),
            hidden_content=(),
            reconciliation=(),
            det_llm_disagreements=(),
            escalation_units=units,
            dropped_unrequested_items=0,
            row_signals=(),
        ),
        cost=CostBlock(
            stages=(stage,), total_usd=usd, budget_usd=Decimal(1), latency_source="recorded"
        ),
        models_returned=() if deterministic else ("fixture-model",),
    )
