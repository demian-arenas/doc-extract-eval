"""The three-tier escalation gate (SPEC §5.3).

The tiers alone decide what escalates:

1. a visible sheet with no detected table (``header_confidence`` below the floor);
2. a row of a detected table whose base item has an abstained field, ignoring
   fields abstained only as ``EXPLICIT_UNANSWERABLE``;
3. a commercial addendum sentence no applied deterministic op consumed.

`rule_F2` only orders the units under the per-package budget: addendum units
first (a fixed priority above every row score), then by descending score, with
ties broken by (sheet position, row index). Units that do not fit are skipped.
The weights and the floor are versioned here and hashed into `gate_config_sha`;
they are never fit to data.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from doc_extract_eval.domain.canonical import canonical_sha256
from doc_extract_eval.domain.enums import AbstainReason
from doc_extract_eval.domain.models import LineItem, RowSignals, SpanRef

from .deterministic import LINE_FIELDS, Clause, Extraction

GATE_VERSION = "1.0.0"
SCORE_QUANTUM = Decimal("0.001")
# Calibrated on dev dialects A–D only: every dev sheet maps all three required roles
# exactly (confidence 1.000), a fuzzy complete header scores ≥ 0.85 per role (so a
# mean ≥ 0.850), and a header missing one required role scores at most 2/3 (0.667).
HEADER_CONFIDENCE_FLOOR = Decimal("0.850")
F1_WEIGHTS: Mapping[str, int] = {
    "not_table_detected": 4,
    "addendum_unparsed_mention": 3,
    "mention_not_applied": 2,
    "op_applied": 1,
    "uom_unrecognized": 2,
    "qty_parse_fail": 2,
    "price_parse_fail": 2,
    "arith_mismatch": 2,
    "formula_uncached": 2,
    "lead_parse_fail": 1,
    "decimal_comma_suspect": 1,
    "packish_text": 1,
    "pack_pattern": 1,
    "price_basis_token": 1,
    "multirow_header_flag": 1,
    "row_in_merged_range": 1,
    "subtotal_mismatch_region": 1,
    "has_comment": 1,
    "header_gap": 2,  # × (1 - header_match_score)
}
F2_WEIGHTS: Mapping[str, int] = {"has_null_fields": 4, "in_table_not_emitted": 2}
ADDENDUM_PRIORITY = Decimal(100)


@dataclass(frozen=True)
class GateConfig:
    header_confidence_floor: Decimal = HEADER_CONFIDENCE_FLOOR
    f1_weights: Mapping[str, int] = field(default_factory=lambda: dict(F1_WEIGHTS))
    f2_weights: Mapping[str, int] = field(default_factory=lambda: dict(F2_WEIGHTS))
    addendum_priority: Decimal = ADDENDUM_PRIORITY

    @property
    def sha(self) -> str:
        return canonical_sha256(
            {
                "gate_version": GATE_VERSION,
                "header_confidence_floor": self.header_confidence_floor,
                "f1_weights": dict(sorted(self.f1_weights.items())),
                "f2_weights": dict(sorted(self.f2_weights.items())),
                "addendum_priority": self.addendum_priority,
                "score_quantum": SCORE_QUANTUM,
            }
        )


GATE_CONFIG = GateConfig()


def gate_config_sha() -> str:
    return GATE_CONFIG.sha


def _q(value: Decimal) -> Decimal:
    return value.quantize(SCORE_QUANTUM, rounding=ROUND_HALF_UP)


def rule_f1(s: RowSignals, config: GateConfig = GATE_CONFIG) -> Decimal:
    w = config.f1_weights
    mention = s.addendum_mentions_sku or s.addendum_mentions_line
    terms = {
        "not_table_detected": not s.table_detected,
        "addendum_unparsed_mention": s.addendum_unparsed_mention,
        "mention_not_applied": mention and not s.addendum_op_applied,
        "op_applied": s.addendum_op_applied,
        "uom_unrecognized": s.uom_unrecognized,
        "qty_parse_fail": s.qty_parse_fail,
        "price_parse_fail": s.price_parse_fail,
        "arith_mismatch": s.arith_mismatch,
        "formula_uncached": s.formula_uncached,
        "lead_parse_fail": s.lead_parse_fail,
        "decimal_comma_suspect": s.decimal_comma_suspect,
        "packish_text": s.packish_text,
        "pack_pattern": s.pack_pattern,
        "price_basis_token": s.price_basis_token,
        "multirow_header_flag": s.multirow_header_flag,
        "row_in_merged_range": s.row_in_merged_range,
        "subtotal_mismatch_region": s.subtotal_mismatch_region,
        "has_comment": s.has_comment,
    }
    total = sum((Decimal(w[name]) for name, on in terms.items() if on), Decimal(0))
    total += Decimal(w["header_gap"]) * (1 - s.header_match_score)
    return _q(total)


def rule_f2(s: RowSignals, config: GateConfig = GATE_CONFIG) -> Decimal:
    w = config.f2_weights
    total = rule_f1(s, config)
    if s.det_n_null_fields > 0:
        total += w["has_null_fields"]
    if s.in_detected_table and not s.det_emitted:
        total += w["in_table_not_emitted"]
    return _q(total)


# --- Units ----------------------------------------------------------------------------------------

Tier = Literal["sheet", "row", "addendum_residual"]


@dataclass(frozen=True)
class Unit:
    unit_id: str
    tier: Tier
    doc_id: str
    sheet: str | None
    rows: tuple[int, ...]
    clause: Clause | None
    rule_f2: Decimal
    order: tuple[int, int, int]  # (tier group, sheet position or document order, row or sentence)

    @property
    def span(self) -> SpanRef | None:
        return None if self.clause is None else self.clause.span


def escalates(item: LineItem) -> bool:
    """Tier 2: an abstained field other than one abstained only as ``EXPLICIT_UNANSWERABLE``."""
    return any(
        getattr(item, name).value is None
        and getattr(item, name).abstain_reason is not AbstainReason.EXPLICIT_UNANSWERABLE
        for name in LINE_FIELDS
    )


def units(
    extraction: Extraction,
    signals: Sequence[RowSignals],
    consumed: frozenset[SpanRef],
    doc_order: Mapping[str, int],
    config: GateConfig = GATE_CONFIG,
) -> tuple[Unit, ...]:
    """Every tier 1–3 unit of a package, in budget order."""
    scores = {(s.sheet, s.row): rule_f2(s, config) for s in signals}
    out: list[Unit] = []
    for clause in extraction.clauses:
        if clause.commercial and clause.span not in consumed:
            out.append(
                Unit(
                    unit_id=f"{clause.doc_id}#{clause.index}",
                    tier="addendum_residual",
                    doc_id=clause.doc_id,
                    sheet=None,
                    rows=(),
                    clause=clause,
                    rule_f2=config.addendum_priority,
                    order=(0, doc_order[clause.doc_id], clause.index),
                )
            )
    workbook = extraction.workbook_id
    for analysis in extraction.sheets:
        assert workbook is not None
        name, position = analysis.sheet.name, analysis.sheet.position
        if not analysis.detected:
            rows = tuple(row.index for row in analysis.sheet.rows if not row.hidden)
            if not rows:
                continue
            out.append(
                Unit(
                    unit_id=f"{workbook}!{name}!sheet",
                    tier="sheet",
                    doc_id=workbook,
                    sheet=name,
                    rows=rows,
                    clause=None,
                    rule_f2=max(scores.get((name, r), Decimal(0)) for r in rows),
                    order=(1, position, rows[0]),
                )
            )
            continue
        for item in analysis.items:
            if escalates(item):
                row = item.anchor.row
                out.append(
                    Unit(
                        unit_id=f"{workbook}!{name}!r{row}",
                        tier="row",
                        doc_id=workbook,
                        sheet=name,
                        rows=(row,),
                        clause=None,
                        rule_f2=scores.get((name, row), Decimal(0)),
                        order=(1, position, row),
                    )
                )
    return tuple(sorted(out, key=lambda u: (u.order[0], -u.rule_f2, u.order[1], u.order[2])))


def plan(
    ordered: Sequence[Unit],
    cost: Callable[[Sequence[Unit]], Decimal],
    budget_usd: Decimal,
) -> tuple[tuple[Unit, ...], tuple[Unit, ...]]:
    """Greedy admission in budget order: (sent, skipped).

    ``cost`` is the worst-case USD of the calls a unit set needs; a unit that would
    take the set over ``budget_usd`` is skipped, and later units may still fit.
    """
    sent: list[Unit] = []
    skipped: list[Unit] = []
    for unit in ordered:
        if cost([*sent, unit]) <= budget_usd:
            sent.append(unit)
        else:
            skipped.append(unit)
    return tuple(sent), tuple(skipped)
