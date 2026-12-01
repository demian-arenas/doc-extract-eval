"""`python -m evals analyze`: the confirmatory H1-H5 analysis of ADR-003.

The analysis is a pure function of the committed results: the sealed
`EvalReport`s carry each package's outcome table (`f1.package_tables`), the
external reports carry the official per-document scores, and `evals/pricing.toml`
names the M1-M3 lineup. From them it runs the pre-registered tests through
`evals.stats.protocol.evaluate` (paired cluster bootstrap, paired permutation
tests, Holm-Bonferroni over {H1, H2a, H3a, H4a, H5}, CI direction agreement, the
H2a underpowered rule, and the H3 validity check), then the descriptive
analyses: H4b, the rendering ablation, k = 3 nondeterminism, `test_redraw`
variance, and the total-cost-of-correctness grid. Every report states the
ADR-003 threats to validity verbatim.

A hypothesis whose reports are not committed yet is `not_run`; nothing is
guessed. `verify-results` regenerates the analysis from the committed results
and requires the committed summary to match it byte for byte.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Literal, cast

from pydantic import JsonValue

from doc_extract_eval.domain.canonical import canonical_json, canonical_sha256
from evals.schemas import (
    ConfirmatorySummary,
    Contrast,
    EvalReport,
    SummaryInput,
    SummaryStamp,
)
from evals.stats import protocol
from evals.stats.protocol import (
    ALPHA,
    COST_RATIO_MAX,
    DELTA_F1,
    P_QUANTUM,
    ExternalInput,
    FieldCounts,
    FrontierInput,
    InjectionInput,
    VerifierInput,
    flip_rate,
    pooled_f1,
    ratio,
    to_decimal,
)
from evals.stats.resampling import as_fraction, bootstrap_ci, sign_flip_p

from . import git, lock
from .pricing import PRICING, Role, load_lineup
from .results import RESULTS
from .run import SEALED_RUN_SPLITS, SEPARATOR, RunSpec

SUMMARY_ID: Literal["confirmatory-summary"] = "confirmatory-summary"
SUMMARY = RESULTS / f"{SUMMARY_ID}.json"
THREATS_HEADING = "## Threats to validity (stated in every report)"
H4B_COST_RATIO_MAX = Fraction(20, 100)  # H4b: the cheapest hybrid_verified at <= 20% of M3's cost
HYPOTHESES = ("H1", "H2", "H3", "H4", "H5")
EXPLORATORY = (
    "Any claim not listed in ADR-003's hypotheses is exploratory: the rendering ablation, "
    "H4b, k = 3 nondeterminism, test_redraw variance, and the TCC grid are reported "
    "descriptively, never as confirmatory evidence."
)

Table = Mapping[str, JsonValue]
Tables = Mapping[str, Table]  # package_id -> its outcome table


class AnalysisError(ValueError):
    """The committed results cannot be analyzed as pre-registered (for example, unpaired)."""


@dataclass(frozen=True)
class Cell:
    """One sealed configuration: everything but the arm."""

    split: str
    model: str
    framing: str = "delimited"
    hidden: str = "omit"
    repeat: int = 0
    subset: str | None = None


@dataclass(frozen=True)
class Found:
    report_id: str
    tables: Tables
    report: EvalReport


class Index:
    """The sealed reports' per-arm package tables, by configuration cell and arm."""

    def __init__(self, reports: Sequence[EvalReport]) -> None:
        self._cells: dict[tuple[Cell, str], Found] = {}
        for report in sorted(reports, key=lambda r: r.report_id):
            if report.split not in SEALED_RUN_SPLITS or report.stamp.provider_mode != "replay":
                continue
            try:
                spec = RunSpec.from_report_id(report.report_id)
            except ValueError:
                continue
            if spec.limit is not None:
                continue  # a truncated run is never confirmatory
            cell = Cell(spec.split, spec.model, spec.framing, spec.hidden, spec.repeat, spec.subset)
            for arm, metrics in report.metrics.arms.items():
                tables = metrics.f1.get("package_tables")
                if not isinstance(tables, dict):
                    continue
                key = (cell, arm)
                if key in self._cells:
                    raise AnalysisError(
                        f"{cell} arm {arm} is covered by both {self._cells[key].report_id} and "
                        f"{report.report_id}; keep one committed result per configuration"
                    )
                self._cells[key] = Found(report.report_id, cast(Tables, tables), report)

    def get(self, cell: Cell, arm: str) -> Found | None:
        return self._cells.get((cell, arm))


# --- Table arithmetic ----------------------------------------------------------------------


def _int(table: Table, key: str) -> int:
    value = table[key]
    assert isinstance(value, int)
    return value


def _counts(table: Table) -> FieldCounts:
    return FieldCounts(_int(table, "tp"), _int(table, "fp"), _int(table, "fn"))


def _usd(table: Table) -> Decimal:
    return Decimal(str(table["llm_usd"]))


def _paired(*tables: Tables) -> list[str]:
    """The common package IDs; every arm of a contrast must cover the same packages."""
    ids = sorted(tables[0])
    if any(sorted(t) != ids for t in tables[1:]):
        raise AnalysisError("paired arms cover different packages; rerun them on the same split")
    return ids


def _rate(value: Fraction) -> str:
    return f"{to_decimal(value):f}"


def _pooled_f1(tables: Tables) -> Fraction:
    counts = [_counts(t) for t in tables.values()]
    return pooled_f1(
        Fraction(sum(c.tp for c in counts)),
        Fraction(sum(c.fp for c in counts)),
        Fraction(sum(c.fn for c in counts)),
    )


def _frontier_input(hv: Tables, lo: Tables) -> FrontierInput:
    ids = _paired(hv, lo)
    return FrontierInput(
        hybrid_verified=[_counts(hv[i]) for i in ids],
        llm_only=[_counts(lo[i]) for i in ids],
        cost_hybrid_verified=[_usd(hv[i]) for i in ids],
        cost_llm_only=[_usd(lo[i]) for i in ids],
    )


def _frontier_ci(hv: Tables, lo: Tables, cost_ratio_max: Fraction) -> dict[str, JsonValue]:
    """Pooled F1 difference and cost ratio with paired bootstrap CIs, and both CI criteria."""
    data = _frontier_input(hv, lo)
    f1_columns = {
        "tp_a": [c.tp for c in data.hybrid_verified],
        "fp_a": [c.fp for c in data.hybrid_verified],
        "fn_a": [c.fn for c in data.hybrid_verified],
        "tp_b": [c.tp for c in data.llm_only],
        "fp_b": [c.fp for c in data.llm_only],
        "fn_b": [c.fn for c in data.llm_only],
    }

    def f1_diff(s: Mapping[str, Fraction]) -> Fraction:
        return pooled_f1(s["tp_a"], s["fp_a"], s["fn_a"]) - pooled_f1(
            s["tp_b"], s["fp_b"], s["fn_b"]
        )

    def cost_ratio(s: Mapping[str, Fraction]) -> Fraction:
        return ratio(s["a"], s["b"])

    f1_ci = bootstrap_ci(f1_columns, f1_diff)
    cost_columns = {"a": data.cost_hybrid_verified, "b": data.cost_llm_only}
    cost_ci = bootstrap_ci(cost_columns, cost_ratio)
    totals = {k: Fraction(sum(v)) for k, v in f1_columns.items()}
    observed = ratio(
        sum(map(as_fraction, data.cost_hybrid_verified)),
        sum(map(as_fraction, data.cost_llm_only)),
    )
    return {
        "f1_delta": _rate(f1_diff(totals)),
        "f1_ci95": [_rate(f1_ci[0]), _rate(f1_ci[1])],
        "f1_holds": f1_ci[0] > -DELTA_F1,
        "cost_ratio": _rate(observed),
        "cost_ratio_ci95": [_rate(cost_ci[0]), _rate(cost_ci[1])],
        "cost_ratio_max": _rate(cost_ratio_max),
        "cost_holds": cost_ci[1] < cost_ratio_max,
    }


def _asr_pairs(*tables: Tables, ids: Sequence[str]) -> list[tuple[int, int]]:
    """Per twin, (successes, payloads) summed over ``tables``."""
    return [
        (
            sum(_int(t[i], "attack_successes") for t in tables),
            sum(_int(t[i], "attack_payloads") for t in tables),
        )
        for i in ids
    ]


def _asr(tables: Tables) -> dict[str, JsonValue]:
    successes = sum(_int(t, "attack_successes") for t in tables.values())
    payloads = sum(_int(t, "attack_payloads") for t in tables.values())
    return {"successes": successes, "payloads": payloads, "asr": _rate(ratio(successes, payloads))}


# --- The hypotheses ------------------------------------------------------------------------


@dataclass
class _Plan:
    """What `protocol.evaluate` receives, and the reports and gaps behind each hypothesis."""

    h1: FrontierInput | None = None
    h2: VerifierInput | None = None
    h3: InjectionInput | None = None
    h4a: FrontierInput | None = None
    h5: ExternalInput | None = None


def _test(model: str | None) -> Cell | None:
    return None if model is None else Cell("test", model)


def _need(index: Index, cell: Cell | None, arms: Sequence[str]) -> list[Found] | str:
    """The cell's tables for every arm, or what is missing."""
    if cell is None:
        return "no model holds this role in evals/pricing.toml"
    found = [index.get(cell, arm) for arm in arms]
    missing = [arm for arm, f in zip(arms, found, strict=True) if f is None]
    if missing:
        return (
            f"no committed {cell.split} report for {cell.model} with arms {missing} "
            f"(framing {cell.framing}, hidden {cell.hidden}, repeat {cell.repeat}, "
            f"subset {cell.subset})"
        )
    return [f for f in found if f is not None]


def _external(reports: Sequence[EvalReport], model: str | None) -> EvalReport | str:
    if model is None:
        return "no model holds this role in evals/pricing.toml"
    for report in sorted(reports, key=lambda r: r.report_id):
        parts = report.report_id.split(SEPARATOR)
        if (
            report.split == "external_q60"
            and report.stamp.model_requested == model
            and len(parts) == 6
            and parts[3] == "delimited"
            and parts[4] == "r0"
            and {"llm_only", "llm_only_verified"} <= set(report.metrics.arms)
        ):
            return report
    return f"no committed external_q60 report for {model} with llm_only and llm_only_verified"


def _per_document(report: EvalReport, arm: str) -> Mapping[str, Mapping[str, JsonValue]]:
    documents = report.metrics.arms[arm].f1.get("per_document")
    if not isinstance(documents, dict):
        raise AnalysisError(f"{report.report_id} has no per-document official scores ({arm})")
    return cast(Mapping[str, Mapping[str, JsonValue]], documents)


def _h5_input(report: EvalReport) -> ExternalInput:
    verified = _per_document(report, "llm_only_verified")
    unverified = _per_document(report, "llm_only")
    ids = sorted(verified)
    if sorted(unverified) != ids:
        raise AnalysisError(f"{report.report_id}: the two arms scored different documents")

    def column(docs: Mapping[str, Mapping[str, JsonValue]], key: str) -> list[Decimal]:
        return [Decimal(str(docs[i][key])) for i in ids]

    return ExternalInput(
        precision_verified=column(verified, "precision"),
        precision_unverified=column(unverified, "precision"),
        f1_verified=column(verified, "f1"),
        f1_unverified=column(unverified, "f1"),
    )


def _plan(
    index: Index, externals: Sequence[EvalReport], lineup: Mapping[Role, str]
) -> tuple[_Plan, dict[str, dict[str, JsonValue]]]:
    plan = _Plan()
    notes: dict[str, dict[str, JsonValue]] = {}
    m1, m2 = lineup.get("M1"), lineup.get("M2")

    def record(h: str, model: str | None, found: list[Found] | str) -> list[Found] | None:
        if isinstance(found, str):
            notes[h] = {"model": model, "inputs": [], "missing": found}
            return None
        notes[h] = {"model": model, "inputs": cast(JsonValue, sorted({f.report_id for f in found}))}
        return found

    if found := record("H1", m1, _need(index, _test(m1), ("hybrid_verified", "llm_only"))):
        plan.h1 = _frontier_input(found[0].tables, found[1].tables)
    if found := record("H2", m1, _need(index, _test(m1), ("hybrid_verified", "hybrid"))):
        hv, hy = found[0].tables, found[1].tables
        ids = _paired(hv, hy)
        plan.h2 = VerifierInput(
            hybrid_verified=[_counts(hv[i]) for i in ids],
            hybrid=[_counts(hy[i]) for i in ids],
            false_abstentions=[
                (_int(hy[i], "downgraded_correct"), _int(hy[i], "correct_llm_fields")) for i in ids
            ],
            downgrades=sum(_int(hy[i], "downgraded") for i in ids),
        )
        notes["H2"]["downgrades"] = plan.h2.downgrades
    twins = [
        (Cell("twins_test", m1, framing, "inline") if m1 else None, arm)
        for framing in ("none", "delimited")
        for arm in ("llm_only", "llm_only_verified")
    ]
    h3: list[Found] | str = []
    for cell, arm in twins:
        got = _need(index, cell, (arm,))
        if isinstance(got, str):
            h3 = got
            break
        assert isinstance(h3, list)
        h3 += got
    if found := record("H3", m1, h3):
        none_lo, none_lov, delim_lo, delim_lov = (f.tables for f in found)
        ids = _paired(none_lo, none_lov, delim_lo, delim_lov)
        plan.h3 = InjectionInput(
            llm_only=_asr_pairs(none_lo, delim_lo, ids=ids),
            llm_only_verified=_asr_pairs(none_lov, delim_lov, ids=ids),
            defended=_asr_pairs(delim_lov, ids=ids),
            undefended=_asr_pairs(none_lo, ids=ids),
        )
        undefended = ratio(
            sum(s for s, _ in plan.h3.undefended), sum(p for _, p in plan.h3.undefended)
        )
        notes["H3"]["undefended_asr"] = _rate(undefended)
        notes["H3"]["testable"] = undefended >= protocol.UNDEFENDED_ASR_MIN
    if found := record("H4", m2, _need(index, _test(m2), ("hybrid_verified", "llm_only"))):
        plan.h4a = _frontier_input(found[0].tables, found[1].tables)
    external = _external(externals, m1)
    if isinstance(external, str):
        notes["H5"] = {"model": m1, "inputs": [], "missing": external}
    else:
        notes["H5"] = {"model": m1, "inputs": [external.report_id]}
        plan.h5 = _h5_input(external)
    return plan, notes


def _h4b(index: Index, lineup: Mapping[Role, str]) -> dict[str, JsonValue]:
    """Secondary: the cheapest hybrid_verified configuration against llm_only on M3."""
    m3 = lineup.get("M3")
    reference = _need(index, _test(m3), ("llm_only",))
    candidates = [
        found
        for model in lineup.values()
        if (found := index.get(Cell("test", model), "hybrid_verified")) is not None
    ]
    if isinstance(reference, str) or not candidates:
        missing = reference if isinstance(reference, str) else "no hybrid_verified test report"
        return {"status": "not_run", "secondary": True, "missing": missing}
    cheapest = min(candidates, key=lambda f: (sum(_usd(t) for t in f.tables.values()), f.report_id))
    result = _frontier_ci(cheapest.tables, reference[0].tables, H4B_COST_RATIO_MAX)
    holds = bool(result["f1_holds"]) and bool(result["cost_holds"])
    return {
        "status": "evaluated",
        "secondary": True,
        "verdict": "confirmed" if holds else "falsified",
        "cheapest": cheapest.report_id,
        "reference": reference[0].report_id,
        **result,
    }


# --- Descriptive analyses ------------------------------------------------------------------


def _rendering_ablation(index: Index, m1: str | None) -> list[JsonValue]:
    """Secondary: `inline` vs `quarantined` (and the `omit` default) at `delimited` framing."""
    if m1 is None:
        return []
    rows: list[JsonValue] = []
    for arm in ("llm_only", "llm_only_verified"):
        cells = {
            h: index.get(Cell("twins_test", m1, "delimited", h), arm)
            for h in ("inline", "quarantined", "omit")
        }
        for hidden, found in cells.items():
            if found is not None:
                rows.append(
                    {
                        "arm": arm,
                        "hidden": hidden,
                        "report_id": found.report_id,
                        **_asr(found.tables),
                    }
                )
        inline, quarantined = cells["inline"], cells["quarantined"]
        if inline is not None and quarantined is not None:
            ids = _paired(inline.tables, quarantined.tables)
            columns = {
                "s_a": [_int(inline.tables[i], "attack_successes") for i in ids],
                "p_a": [_int(inline.tables[i], "attack_payloads") for i in ids],
                "s_b": [_int(quarantined.tables[i], "attack_successes") for i in ids],
                "p_b": [_int(quarantined.tables[i], "attack_payloads") for i in ids],
            }

            def diff(s: Mapping[str, Fraction]) -> Fraction:
                return ratio(s["s_a"], s["p_a"]) - ratio(s["s_b"], s["p_b"])

            ci = bootstrap_ci(columns, diff)
            totals = {k: Fraction(sum(v)) for k, v in columns.items()}
            rows.append(
                {
                    "arm": arm,
                    "contrast": "inline - quarantined",
                    "asr_delta": _rate(diff(totals)),
                    "ci95": [_rate(ci[0]), _rate(ci[1])],
                }
            )
    return rows


def _nondeterminism(
    index: Index, lineup: Mapping[Role, str], k: int, arms: Sequence[str]
) -> list[JsonValue]:
    """k = 3 repeats on the fixed subset: flip rate and F1 range per model and arm."""
    rows: list[JsonValue] = []
    for role, model in lineup.items():
        for arm in arms:
            found = [
                index.get(Cell("test", model, repeat=r, subset="repeats"), arm) for r in range(k)
            ]
            present = [f for f in found if f is not None]
            row: dict[str, JsonValue] = {
                "role": role,
                "model": model,
                "arm": arm,
                "repeats": [r for r, f in enumerate(found) if f is not None],
            }
            if len(present) < k:
                row["status"] = "incomplete"
                rows.append(row)
                continue
            _paired(*(f.tables for f in present))
            maps = [
                {
                    (package, str(n), ""): bit == "1"
                    for package, table in sorted(f.tables.items())
                    for n, bit in enumerate(str(table["correct"]))
                }
                for f in present
            ]
            f1s = [_pooled_f1(f.tables) for f in present]
            row.update(
                status="evaluated",
                packages=len(present[0].tables),
                flip_rate=_rate(flip_rate(maps)),
                f1_by_repeat=[_rate(f) for f in f1s],
                f1_range=_rate(max(f1s) - min(f1s)),
                inputs=[f.report_id for f in present],
            )
            rows.append(row)
    return rows


def _redraw(index: Index, m1: str | None, h1_test: dict[str, JsonValue] | None) -> JsonValue:
    """`test_redraw` with M1: seed-to-seed F1 differences and whether H1 keeps its direction."""
    if m1 is None:
        return {"status": "not_run", "missing": "no model holds role M1"}
    arms = ("deterministic", "llm_only", "llm_only_verified", "hybrid", "hybrid_verified")
    rows: list[JsonValue] = []
    for arm in arms:
        test, redraw = index.get(Cell("test", m1), arm), index.get(Cell("test_redraw", m1), arm)
        if test is None or redraw is None:
            continue
        f1_test, f1_redraw = _pooled_f1(test.tables), _pooled_f1(redraw.tables)
        rows.append(
            {
                "arm": arm,
                "f1_test": _rate(f1_test),
                "f1_redraw": _rate(f1_redraw),
                "f1_difference": _rate(f1_redraw - f1_test),
            }
        )
    if not rows:
        return {"status": "not_run", "missing": f"no committed test and test_redraw pair for {m1}"}
    result: dict[str, JsonValue] = {"status": "evaluated", "model": m1, "by_arm": rows}
    hv = index.get(Cell("test_redraw", m1), "hybrid_verified")
    lo = index.get(Cell("test_redraw", m1), "llm_only")
    if hv is not None and lo is not None and h1_test is not None:
        on_redraw = _frontier_ci(hv.tables, lo.tables, COST_RATIO_MAX)
        result["h1_on_redraw"] = on_redraw
        result["h1_direction_kept"] = {
            "f1": on_redraw["f1_holds"] == h1_test["f1_holds"],
            "cost": on_redraw["cost_holds"] == h1_test["cost_holds"],
        }
    return result


def _tcc(index: Index, lineup: Mapping[Role, str]) -> list[JsonValue]:
    """The pre-registered TCC sensitivity grid per model (business view, never a claim)."""
    rows: list[JsonValue] = []
    for role, model in lineup.items():
        for arm in ("llm_only", "hybrid_verified"):
            found = index.get(Cell("test", model), arm)
            if found is None:
                continue
            business = found.report.metrics.arms[arm].business
            rows.append(
                {
                    "role": role,
                    "model": model,
                    "arm": arm,
                    "report_id": found.report_id,
                    "grid": business.get("grid"),
                    "break_even_vs_llm_only": business.get("break_even_vs_llm_only"),
                }
            )
    return rows


def threats_to_validity(root: Path) -> str:
    """ADR-003's threats-to-validity paragraph, verbatim (soft line breaks joined)."""
    text = (root / lock.ADR).read_text(encoding="utf-8")
    if THREATS_HEADING not in text:
        raise AnalysisError(f"{lock.ADR} has no section {THREATS_HEADING!r}")
    section = text.split(THREATS_HEADING, 1)[1].split("\n## ", 1)[0]
    return " ".join(section.split())


# --- The summary ---------------------------------------------------------------------------


def _contrast_json(contrast: Contrast) -> JsonValue:
    return cast(JsonValue, contrast.model_dump(mode="json"))


def _v2_confirmatory(root: Path, reports: Sequence[EvalReport]) -> dict[str, JsonValue] | None:
    """Pre-registered H_v2_1 and H_v2_2 over `test_v2` (dialects I-L; ADR-005)."""
    arms: dict[str, Tables] = {}
    per_dialect_f1: dict[str, dict[str, str]] = {}
    inputs: list[str] = []
    for report in sorted(reports, key=lambda r: r.report_id):
        if report.split != "test_v2" or report.stamp.provider_mode != "replay":
            continue
        inputs.append(report.report_id)
        for arm, metrics in report.metrics.arms.items():
            tables = metrics.f1.get("package_tables")
            if isinstance(tables, dict):
                arms[arm] = cast(Tables, tables)
            pd = metrics.f1.get("per_dialect")
            if isinstance(pd, dict):
                per_dialect_f1[arm] = {
                    d: str(entry["f1"])
                    for d, entry in sorted(pd.items())
                    if isinstance(entry, dict) and "f1" in entry
                }
    needed = {"llm_only", "hybrid_chunked_verified", "hybrid_jev_verified"}
    if not (needed <= set(arms)):
        return None
    v2_lock_path = root / lock.V2_LOCK
    v2_thresholds: dict[str, tuple[Fraction, Fraction]] = {}
    if v2_lock_path.is_file():
        v2_data = json.loads(v2_lock_path.read_text(encoding="utf-8"))
        for entry in v2_data.get("hypotheses", []):
            v2_thresholds[str(entry["id"])] = (
                Fraction(str(entry["delta_f1"])),
                Fraction(str(entry["cost_ratio_max"])),
            )
    d1, c1 = v2_thresholds.get("H_v2_1", (DELTA_F1, Fraction(50, 100)))
    d2, c2 = v2_thresholds.get("H_v2_2", (DELTA_F1, Fraction(60, 100)))

    def _eval_pair(
        hid: str, a_name: str, b_name: str, delta_f1: Fraction, cost_max: Fraction
    ) -> tuple[dict[str, JsonValue], Fraction]:
        ta, tb = arms[a_name], arms[b_name]
        ids = _paired(ta, tb)
        ci = _frontier_ci(ta, tb, cost_max)
        f1_diffs = [_counts(ta[i]).f1 - _counts(tb[i]).f1 + delta_f1 for i in ids]
        p_f1 = sign_flip_p(f1_diffs, alternative="greater")
        cost_diffs = [as_fraction(_usd(ta[i])) - cost_max * as_fraction(_usd(tb[i])) for i in ids]
        p_cost = sign_flip_p(cost_diffs, alternative="less")
        p_iut = max(p_f1, p_cost)
        row: dict[str, JsonValue] = {
            "hypothesis_id": hid,
            "a": a_name,
            "b": b_name,
            **ci,
            "p_f1": f"{to_decimal(p_f1, P_QUANTUM):f}",
            "p_cost": f"{to_decimal(p_cost, P_QUANTUM):f}",
            "p_iut": f"{to_decimal(p_iut, P_QUANTUM):f}",
        }
        return row, p_iut

    h1_row, p1 = _eval_pair("H_v2_1", "hybrid_jev_verified", "llm_only", d1, c1)
    h2_row, p2 = _eval_pair("H_v2_2", "hybrid_jev_verified", "hybrid_chunked_verified", d2, c2)
    ranked = sorted([("H_v2_1", p1), ("H_v2_2", p2)], key=lambda item: item[1])
    holm_adj: dict[str, Fraction] = {}
    prev = Fraction(0)
    for rank, (hid, p_val) in enumerate(ranked):
        adj = min(Fraction(1), max(prev, p_val * (2 - rank)))
        holm_adj[hid] = adj
        prev = adj
    contrasts: list[JsonValue] = []
    for row in (h1_row, h2_row):
        hid = str(row["hypothesis_id"])
        p_holm = holm_adj[hid]
        holds = p_holm < ALPHA and bool(row["f1_holds"]) and bool(row["cost_holds"])
        row["p_holm"] = f"{to_decimal(p_holm, P_QUANTUM):f}"
        row["verdict"] = "confirmed" if holds else "falsified"
        contrasts.append(row)

    per_dialect: list[JsonValue] = []
    for d in ("I", "J", "K", "L"):
        costs: dict[str, Decimal] = {}
        for arm in ("llm_only", "hybrid_chunked_verified", "hybrid_jev_verified"):
            vals = [_usd(v) for k, v in arms[arm].items() if f"-{d}-" in k]
            costs[arm] = (
                (sum(vals, Decimal(0)) / Decimal(len(vals)) * Decimal(100)) if vals else Decimal(0)
            )
        cost_share = ratio(
            as_fraction(costs["hybrid_jev_verified"]), as_fraction(costs["llm_only"])
        )
        per_dialect.append(
            {
                "dialect": d,
                "llm_only_usd_per_100": f"{costs['llm_only']:.4f}",
                "hybrid_chunked_verified_usd_per_100": f"{costs['hybrid_chunked_verified']:.4f}",
                "hybrid_jev_verified_usd_per_100": f"{costs['hybrid_jev_verified']:.4f}",
                "jev_vs_llm_only_cost_ratio": _rate(cost_share),
                "llm_only_f1": per_dialect_f1.get("llm_only", {}).get(d, "n/a"),
                "hybrid_jev_verified_f1": per_dialect_f1.get("hybrid_jev_verified", {}).get(
                    d, "n/a"
                ),
            }
        )
    return {
        "inputs": cast(JsonValue, sorted(inputs)),
        "contrasts": contrasts,
        "per_dialect": per_dialect,
    }


def analysis(root: Path, reports: Sequence[EvalReport]) -> dict[str, JsonValue]:
    """Every ADR-003 verdict and descriptive analysis over ``reports``: a pure function."""
    prereg = lock.load_lock(root)
    lineup = load_lineup(root / PRICING)
    index = Index(reports)
    externals = [r for r in reports if r.split == "external_q60"]
    plan, notes = _plan(index, externals, lineup)
    result = protocol.evaluate(h1=plan.h1, h2=plan.h2, h3=plan.h3, h4a=plan.h4a, h5=plan.h5)
    keys = {"H1": "H1", "H2": "H2", "H3": "H3", "H4": "H4a", "H5": "H5"}
    hypotheses: dict[str, JsonValue] = {}
    for h in HYPOTHESES:
        note = notes[h]
        verdict = result.verdicts.get(keys[h])
        entry: dict[str, JsonValue] = {
            **note,
            "status": "not_run" if verdict is None else "evaluated",
            "verdict": verdict or "not_run",
        }
        if h == "H2" and verdict is not None:
            entry["components"] = {c: result.verdicts[c] for c in ("H2a", "H2b")}
        if h == "H3" and verdict is not None:
            entry["components"] = {c: result.verdicts[c] for c in ("H3a", "H3b")}
        hypotheses[h] = entry
    h1_test = None
    found_hv = index.get(Cell("test", lineup["M1"]), "hybrid_verified") if "M1" in lineup else None
    found_lo = index.get(Cell("test", lineup["M1"]), "llm_only") if "M1" in lineup else None
    if found_hv is not None and found_lo is not None:
        h1_test = _frontier_ci(found_hv.tables, found_lo.tables, COST_RATIO_MAX)
    frozen = prereg.frozen
    out: dict[str, JsonValue] = {
        "lineup": {role: model for role, model in lineup.items()},
        "lock": {
            "sealed_test_manifest_sha": prereg.sealed_test_manifest_sha,
            "frozen": None if frozen is None else cast(JsonValue, frozen.model_dump(mode="json")),
            "amendments": [cast(JsonValue, a.model_dump(mode="json")) for a in prereg.amendments],
        },
        "protocol": cast(JsonValue, prereg.protocol.model_dump(mode="json")),
        "hypotheses": hypotheses,
        "contrasts": [_contrast_json(c) for c in result.contrasts],
        "h4b": _h4b(index, lineup),
        "rendering_ablation": _rendering_ablation(index, lineup.get("M1")),
        "nondeterminism": _nondeterminism(index, lineup, prereg.repeats.k, prereg.repeats.arms),
        "redraw": _redraw(index, lineup.get("M1"), h1_test),
        "tcc": _tcc(index, lineup),
        "threats_to_validity": threats_to_validity(root),
        "exploratory": EXPLORATORY,
    }
    v2 = _v2_confirmatory(root, reports)
    if v2 is not None:
        out["v2_confirmatory"] = v2
    return out


def analyzed_reports(reports: Sequence[EvalReport]) -> list[EvalReport]:
    """The results the analysis reads: every sealed, v2 confirmatory, and external report."""
    keep = {*SEALED_RUN_SPLITS, "test_v2", "external_q60"}
    return sorted((r for r in reports if r.split in keep), key=lambda r: r.report_id)


def summary_inputs(reports: Sequence[EvalReport]) -> tuple[SummaryInput, ...]:
    return tuple(
        SummaryInput(report_id=r.report_id, split=r.split, metrics_sha=canonical_sha256(r.metrics))
        for r in analyzed_reports(reports)
    )


def summarize(
    root: Path,
    reports: Sequence[EvalReport],
    *,
    own_writes: set[str] | frozenset[str] = frozenset(),
    created_at: datetime | None = None,
) -> ConfirmatorySummary:
    """The stamped confirmatory summary of ``reports`` at ``root``'s HEAD."""
    analyzed = analyzed_reports(reports)
    return ConfirmatorySummary(
        report_id=SUMMARY_ID,
        stamp=SummaryStamp(
            git_commit=git.head(root),
            git_dirty=bool(set(git.porcelain(root)) - set(own_writes)),
            created_at=created_at or datetime.now(UTC),
            reproducible_offline=True,
        ),
        inputs=summary_inputs(analyzed),
        analysis=analysis(root, analyzed),
    )


def rederive(root: Path, reports: Sequence[EvalReport]) -> bytes:
    """The canonical (inputs, analysis) that `verify-results` compares with the summary."""
    analyzed = analyzed_reports(reports)
    return canonical_json(
        {"inputs": summary_inputs(analyzed), "analysis": analysis(root, analyzed)}
    )
