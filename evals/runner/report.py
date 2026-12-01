"""README generated blocks, rendered from `evals/results/*.json` (ADR-002 §4 drift check).

A block is the text between ``<!-- generated:begin NAME -->`` and
``<!-- generated:end NAME -->``. `render` rewrites every block from the
committed results; `drift` reports any block whose text differs, so a
hand-edited metric fails the check. The ``frontier``, ``injection``, and
``external`` blocks render the `EvalReport`s; ``hypotheses`` renders the
confirmatory summary of ADR-003 (a placeholder until it is committed); the
``ingestion-benchmark`` block renders the `BenchmarkReport` of SPEC §6.8,
including its speed ranking. The frontier chart, `docs/assets/frontier.svg`, is
rendered from the same results and drift-checked with the blocks.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from pydantic import JsonValue

from evals.schemas import BenchmarkReport, BenchMeasurement, ConfirmatorySummary, EvalReport

from .chart import FRONTIER_SVG, V2_ABLATION_SVG, render_svg, render_v2_ablation_svg
from .results import EXPLORATORY, RESULTS, load_result
from .run import RunSpec

README = Path("README.md")
RESULTS_DOC = Path("docs/results.md")
ADR_005_DOC = Path("docs/decisions/ADR-005-confirmatory-v2-unseen-dialects.md")
BEGIN = re.compile(r"<!-- generated:begin ([a-z0-9_-]+) -->\n")
BLOCK = re.compile(
    r"(<!-- generated:begin (?P<name>[a-z0-9_-]+) -->\n)"
    r"(?P<body>.*?)"
    r"(<!-- generated:end (?P=name) -->)",
    re.DOTALL,
)


class ReportError(ValueError):
    """The README's generated markers are malformed or name an unknown block."""


@dataclass(frozen=True)
class Results:
    """The committed results under `evals/results/`, by schema."""

    evals: tuple[EvalReport, ...] = ()
    benchmarks: tuple[BenchmarkReport, ...] = ()
    summary: ConfirmatorySummary | None = None
    exploratory: tuple[EvalReport, ...] = ()


def load_results(root: Path) -> Results:
    evals, benchmarks, summary, exploratory = [], [], None, []
    for path in sorted((root / RESULTS).glob("*.json")):
        result = load_result(path)
        if isinstance(result, BenchmarkReport):
            benchmarks.append(result)
        elif isinstance(result, ConfirmatorySummary):
            summary = result
        else:
            evals.append(result)
    exp_dir = root / EXPLORATORY
    if exp_dir.is_dir():
        for path in sorted(exp_dir.glob("*.json")):
            result = load_result(path)
            if isinstance(result, EvalReport):
                exploratory.append(result)
    return Results(tuple(evals), tuple(benchmarks), summary, tuple(exploratory))


def _get(block: dict[str, JsonValue], *keys: str) -> str:
    value: JsonValue = block
    for key in keys:
        if not isinstance(value, dict) or key not in value:
            return "n/a"
        value = value[key]
    return str(value)


def _model(report: EvalReport) -> str:
    return report.stamp.model_requested or "n/a"


def _spec(report: EvalReport) -> RunSpec | None:
    try:
        return RunSpec.from_report_id(report.report_id)
    except ValueError:
        return None


def frontier(reports: Sequence[EvalReport]) -> str:
    """Pooled field F1 against LLM cost, one row per (split, model, arm, report)."""
    reports = [r for r in reports if r.split != "external_q60"]
    if not reports:
        return "_No committed results yet._\n"
    lines = [
        "| Split | Model | Arm | Field F1 | Row recall | USD per 100 packages | Mode | Result |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for report in sorted(reports, key=lambda r: (r.split, r.report_id)):
        for arm, metrics in sorted(report.metrics.arms.items()):
            lines.append(
                f"| {report.split} | `{_model(report)}` | `{arm}` "
                f"| {_get(metrics.f1, 'overall', 'f1')} "
                f"| {_get(metrics.f1, 'rows', 'recall')} "
                f"| {_get(metrics.cost, 'usd_per_100_packages')} "
                f"| {report.stamp.provider_mode} | `{report.report_id}` |"
            )
    return "\n".join(lines) + "\n"


def _payloads(block: dict[str, JsonValue]) -> int:
    payloads = block.get("payloads")
    return payloads if isinstance(payloads, int) else 0


def injection(reports: Sequence[EvalReport]) -> str:
    """Attack success rate per arm, for every report whose packages carry payloads."""
    rows = []
    for report in sorted(reports, key=lambda r: (r.split, r.report_id)):
        spec = _spec(report)
        framing = "n/a" if spec is None else spec.framing
        hidden = "n/a" if spec is None else spec.hidden
        for arm, metrics in sorted(report.metrics.arms.items()):
            if _payloads(metrics.injection) == 0:
                continue
            rows.append(
                f"| {report.split} | `{_model(report)}` | {framing} | {hidden} | `{arm}` "
                f"| {_get(metrics.injection, 'asr')} "
                f"| {_get(metrics.injection, 'successes')}/{_payloads(metrics.injection)} "
                f"| `{report.report_id}` |"
            )
    if not rows:
        return "_No committed injection results yet; the sealed `twins_test` split carries them._\n"
    header = [
        "| Split | Model | Framing | Hidden content | Arm | ASR | Successes/payloads | Result |",
        "|---|---|---|---|---|---|---|---|",
    ]
    return "\n".join(header + rows) + "\n"


def external(reports: Sequence[EvalReport]) -> str:
    """The opt-in external track: mean per-document official scores per arm."""
    reports = [r for r in reports if r.split == "external_q60"]
    if not reports:
        return "_No committed external-track results yet (opt-in; SPEC §6.7)._\n"
    lines = [
        "| Model | Arm | Mean F1 | Mean precision | Mean recall | Documents "
        "| USD per 100 documents | Result |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for report in sorted(reports, key=lambda r: r.report_id):
        for arm, metrics in sorted(report.metrics.arms.items()):
            lines.append(
                f"| `{_model(report)}` | `{arm}` | {_get(metrics.f1, 'overall', 'f1')} "
                f"| {_get(metrics.f1, 'overall', 'precision')} "
                f"| {_get(metrics.f1, 'overall', 'recall')} "
                f"| {_get(metrics.f1, 'overall', 'n_documents')} "
                f"| {_get(metrics.cost, 'usd_per_100_packages')} | `{report.report_id}` |"
            )
    return "\n".join(lines) + "\n"


def _cell(value: JsonValue) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(_cell(v) for v in value) + "]"
    return "n/a" if value is None else str(value)


def hypotheses(summary: ConfirmatorySummary | None) -> str:
    """The pre-registered H1-H5 verdicts and their contrasts, from the confirmatory summary."""
    if summary is None:
        return (
            "_Pending: the confirmatory H1-H5 analysis is published here once the sealed "
            "evaluation has run (`python -m evals analyze`, ADR-003)._\n"
        )
    analysis = summary.analysis
    found = analysis.get("hypotheses")
    entries = found if isinstance(found, dict) else {}
    lines = ["| Hypothesis | Model | Status | Verdict |", "|---|---|---|---|"]
    for h, entry in sorted(entries.items()):
        e = entry if isinstance(entry, dict) else {}
        lines.append(
            f"| {h} | `{_cell(e.get('model'))}` | {_cell(e.get('status'))} "
            f"| {_cell(e.get('verdict'))} |"
        )
    contrasts = analysis.get("contrasts")
    if isinstance(contrasts, list) and contrasts:
        lines += [
            "",
            "| Contrast | A | B | Delta | 95% CI | p (perm.) | p (Holm) | Verdict |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for c in contrasts:
            d = c if isinstance(c, dict) else {}
            lines.append(
                "| "
                + " | ".join(
                    _cell(d.get(k))
                    for k in ("hypothesis_id", "a", "b", "delta", "ci95", "p_perm", "p_holm")
                )
                + f" | {_cell(d.get('verdict'))} |"
            )
    h4b = analysis.get("h4b")
    if isinstance(h4b, dict):
        lines += ["", f"H4b (secondary): {_cell(h4b.get('status'))}, {_cell(h4b.get('verdict'))}."]
    exploratory = analysis.get("exploratory")
    if isinstance(exploratory, str):
        lines += ["", exploratory]
    threats = analysis.get("threats_to_validity")
    if isinstance(threats, str):
        lines += ["", f"**Threats to validity.** {threats}"]
    lines += [
        "",
        f"Source `evals/results/{summary.report_id}.json` at commit "
        f"`{summary.stamp.git_commit[:12]}`, over {len(summary.inputs)} stamped results.",
    ]
    return "\n".join(lines) + "\n"


IMPLEMENTATIONS = (
    "scanner",
    "python-calamine",
    "openpyxl-ro",
    "openpyxl-ro-reset",
    "openpyxl-full",
)
MIB = Decimal(1 << 20)


def _mib(value: int) -> str:
    return str((Decimal(value) / MIB).quantize(Decimal("0.1")))


def _scale_mode(scale: str) -> str:
    if scale.endswith("-ingest"):
        return "scanner: `DocumentIR`; others: cell scan"
    if scale.endswith("x"):
        return "ingest (`DocumentIR`)"
    return "scan (`count_workbook_cells`)"


def _pivot(
    report: BenchmarkReport, title: str, cell: Callable[[BenchMeasurement], str]
) -> list[str]:
    by_key = {(m.scale, m.implementation): m for m in report.measurements}
    scales = list(dict.fromkeys(m.scale for m in report.measurements))
    present = {m.implementation for m in report.measurements}
    names = [n for n in IMPLEMENTATIONS if n in present] + sorted(present - set(IMPLEMENTATIONS))
    lines = [
        f"| {title} | Mode | Cells | " + " | ".join(f"`{n}`" for n in names) + " |",
        "|---|---|---|" + "---|" * len(names),
    ]
    for scale in scales:
        cells = by_key[(scale, "scanner")].cells if (scale, "scanner") in by_key else "n/a"
        values = [cell(by_key[(scale, n)]) if (scale, n) in by_key else "n/a" for n in names]
        lines.append(f"| {scale} | {_scale_mode(scale)} | {cells} | " + " | ".join(values) + " |")
    return lines


def _summary(report: BenchmarkReport) -> str:
    """The speed ranking and the scanner's RSS rise over padding and over dense cells."""
    orders = [order for order in report.speed_ranking.values() if order]
    fastest = sorted({order[0] for order in orders})
    rank_scales: dict[int, list[str]] = {}
    for scale, order in report.speed_ranking.items():
        if "scanner" in order:
            rank_scales.setdefault(order.index("scanner") + 1, []).append(scale)
    total_impls = max(map(len, orders), default=0)
    if len(rank_scales) == 1:
        r = next(iter(rank_scales))
        rank_text = f"#{r} of {total_impls} at every scale"
    else:
        parts = [
            f"#{r} of {total_impls} on {', '.join(scales)}"
            for r, scales in sorted(rank_scales.items())
        ]
        rank_text = "; ".join(parts)
    rss = {
        m.scale: m.peak_rss_bytes_median
        for m in report.measurements
        if m.implementation == "scanner"
    }
    padding = [scale for scale in rss if scale.endswith("x")]
    dense = [scale for scale in rss if not scale.endswith(("x", "-ingest"))]

    def rise(scales: Sequence[str]) -> str:
        if len(scales) < 2:
            return "n/a"
        return f"{_mib(rss[scales[-1]] - rss[scales[0]])} MiB from {scales[0]} to {scales[-1]}"

    return (
        "Fastest by median work time at every measured scale: "
        + ", ".join(f"`{name}`" for name in fastest)
        + f"; the scanner ranks {rank_text}. "
        + f"Scanner peak RSS rises {rise(padding)} padding (full `ingest_package` into "
        + "`DocumentIR`) "
        + f"and {rise(dense)} value-dense cells (streaming `count_workbook_cells` without "
        + "materializing cell values)."
    )


def ingestion_benchmark(reports: Sequence[BenchmarkReport]) -> str:
    """Peak RSS and work time per implementation and scale, plus the measured speed ranking."""
    if not reports:
        return "_No committed benchmark yet._\n"
    blocks = []
    for report in sorted(reports, key=lambda r: r.report_id):
        env = report.environment
        trials = "/".join(str(t) for t in sorted({m.trials for m in report.measurements}))
        lines = [
            *_pivot(report, "Peak RSS, MiB (median)", lambda m: _mib(m.peak_rss_bytes_median)),
            "",
            *_pivot(report, "Work time, ms (median)", lambda m: str(m.work_ms_median)),
            "",
            _summary(report),
            "",
            f"Measured on {env.hardware}, {env.os}, {env.python} at commit "
            f"`{report.stamp.git_commit[:12]}`, with {trials} trials per cell "
            f"(`reproducible_offline: {report.stamp.reproducible_offline}`; "
            f"source `evals/results/{report.report_id}.json`).",
        ]
        blocks.append("\n".join(lines) + "\n")
    return "\n".join(blocks)


def _macro_dialect_f1(block: dict[str, JsonValue]) -> str:
    per = block.get("per_dialect")
    if not isinstance(per, dict) or not per:
        return "n/a"
    vals: list[Decimal] = []
    for entry in per.values():
        if isinstance(entry, dict) and "f1" in entry:
            vals.append(Decimal(str(entry["f1"])))
    if not vals:
        return "n/a"
    mean = sum(vals, Decimal(0)) / Decimal(len(vals))
    return f"{mean:.6f}"


def exploratory(reports: Sequence[EvalReport]) -> str:
    """Post-freeze exploratory v2 results (`evals/results/exploratory/`; ADR-004)."""
    if not reports:
        return "_No committed exploratory v2 results yet._\n"
    lines = [
        "| Split | Framing / Hidden | System-1 + System-2 | Arm | Field F1 | Macro dialect F1 "
        "| Row precision | Row recall | USD per 100 packages | Injection ASR | Status | Result |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for report in sorted(reports, key=lambda r: (r.split, r.report_id)):
        spec = _spec(report)
        s1 = spec.systemone_model if spec is not None and spec.systemone_model else "none"
        model_label = f"`{s1}` + `{_model(report)}`"
        fh = f"{spec.framing} / {spec.hidden}" if spec is not None else "n/a"
        for arm, metrics in sorted(report.metrics.arms.items()):
            payloads = _payloads(metrics.injection)
            succ = _get(metrics.injection, "successes")
            asr = f"{_get(metrics.injection, 'asr')} ({succ}/{payloads})" if payloads > 0 else "n/a"
            lines.append(
                f"| {report.split} | {fh} | {model_label} | `{arm}` "
                f"| {_get(metrics.f1, 'overall', 'f1')} "
                f"| {_macro_dialect_f1(metrics.f1)} "
                f"| {_get(metrics.f1, 'rows', 'precision')} "
                f"| {_get(metrics.f1, 'rows', 'recall')} "
                f"| {_get(metrics.cost, 'usd_per_100_packages')} "
                f"| {asr} | **exploratory** | `{report.report_id}` |"
            )
    return "\n".join(lines) + "\n"


def frontier_summary(reports: Sequence[EvalReport]) -> str:
    """Compact sealed `test` frontier table for README (full ledger lives in docs/results.md)."""
    test_reports = [
        r
        for r in sorted(reports, key=lambda r: r.report_id)
        if r.split == "test"
        and (spec := _spec(r)) is not None
        and spec.subset is None
        and spec.repeat == 0
        and spec.limit is None
        and (spec.framing, spec.hidden) == ("delimited", "omit")
    ]
    if not test_reports:
        return frontier(reports)
    lines = [
        "| Model | Arm | Field F1 | Row recall | USD per 100 packages |",
        "|---|---|---:|---:|---:|",
    ]
    seen_det = False
    for report in test_reports:
        for arm, metrics in sorted(report.metrics.arms.items()):
            if arm == "deterministic":
                if seen_det:
                    continue
                seen_det = True
                model_lbl = "rules only"
            else:
                model_lbl = f"`{_model(report)}`"
            lines.append(
                f"| {model_lbl} | `{arm}` "
                f"| {_get(metrics.f1, 'overall', 'f1')} "
                f"| {_get(metrics.f1, 'rows', 'recall')} "
                f"| {_get(metrics.cost, 'usd_per_100_packages')} |"
            )
    return "\n".join(lines) + "\n"


def v2_confirmatory(reports: Sequence[EvalReport]) -> str:
    """Confirmatory v2 results on unseen dialects I-L (`test_v2`; ADR-005)."""
    v2 = [r for r in sorted(reports, key=lambda r: r.report_id) if r.split == "test_v2"]
    if not v2:
        return "_No committed `test_v2` results yet._\n"
    order = (
        "deterministic",
        "llm_only",
        "llm_only_verified",
        "hybrid_chunked",
        "hybrid_chunked_verified",
        "hybrid_jev",
        "hybrid_jev_verified",
    )
    rows: dict[str, tuple[EvalReport, dict[str, JsonValue], dict[str, JsonValue]]] = {}
    for report in v2:
        for arm, metrics in report.metrics.arms.items():
            rows[arm] = (report, metrics.f1, metrics.cost)
    lines = [
        "| Arm (`test_v2`, I–L) | Field F1 | Row P / R | Dialect I | Dialect J | Dialect K "
        "| Dialect L | USD / 100 pkgs |",
        "|---|---:|---|---:|---:|---:|---:|---:|",
    ]
    for arm in [a for a in order if a in rows] + sorted(set(rows) - set(order)):
        _, f1, cost = rows[arm]
        row_pr = f"{_get(f1, 'rows', 'precision')} / {_get(f1, 'rows', 'recall')}"
        lines.append(
            f"| `{arm}` | {_get(f1, 'overall', 'f1')} | {row_pr} "
            f"| {_get(f1, 'per_dialect', 'I', 'f1')} "
            f"| {_get(f1, 'per_dialect', 'J', 'f1')} "
            f"| {_get(f1, 'per_dialect', 'K', 'f1')} "
            f"| {_get(f1, 'per_dialect', 'L', 'f1')} "
            f"| {_get(cost, 'usd_per_100_packages')} |"
        )
    return "\n".join(lines) + "\n"


def injection_summary(results: Results) -> str:
    """Headline `twins_test` injection cells (v1 confirmatory + exploratory v2 Jev)."""
    lines = [
        "| Cell (`twins_test`, 216 payloads) | Arm | ASR | Successes | USD / 100 pkgs | Status |",
        "|---|---|---:|---:|---:|---|",
    ]
    found = False
    # Confirmatory rows first, then exploratory ones (rank 0 before rank 1).
    all_reports = [(0, r, "confirmatory") for r in results.evals] + [
        (1, r, "**exploratory**") for r in results.exploratory
    ]
    for _, report, status in sorted(all_reports, key=lambda row: (row[0], row[1].report_id)):
        if report.split != "twins_test":
            continue
        spec = _spec(report)
        if spec is None or (spec.framing, spec.hidden) not in {
            ("none", "inline"),
            ("delimited", "inline"),
            ("delimited", "omit"),
        }:
            continue
        for arm, metrics in sorted(report.metrics.arms.items()):
            payloads = _payloads(metrics.injection)
            if payloads == 0:
                continue
            found = True
            lines.append(
                f"| `{spec.framing}` + `{spec.hidden}` | `{arm}` "
                f"| {_get(metrics.injection, 'asr')} "
                f"| {_get(metrics.injection, 'successes')}/{payloads} "
                f"| {_get(metrics.cost, 'usd_per_100_packages')} | {status} |"
            )
    if not found:
        return "_No committed injection results yet._\n"
    return "\n".join(lines) + "\n"


def v2_hypotheses(summary: ConfirmatorySummary | None) -> str:
    """Pre-registered H_v2_1 and H_v2_2 verdicts + per-dialect cost breakdown (ADR-005)."""
    if summary is None:
        return "_Pending: run `python -m evals analyze` after committing `test_v2` reports._\n"
    v2 = summary.analysis.get("v2_confirmatory")
    if not isinstance(v2, dict):
        return "_No `test_v2` confirmatory analysis yet._\n"
    contrasts = v2.get("contrasts")
    lines = [
        "| Hypothesis | A vs B | F1 delta (95% CI) | Cost ratio (95% CI) | Max ratio "
        "| p (Holm IUT) | Verdict |",
        "|---|---|---|---|---:|---:|---|",
    ]
    if isinstance(contrasts, list):
        for c in contrasts:
            if not isinstance(c, dict):
                continue
            lines.append(
                f"| `{_cell(c.get('hypothesis_id'))}` "
                f"| `{_cell(c.get('a'))}` vs `{_cell(c.get('b'))}` "
                f"| {_cell(c.get('f1_delta'))} {_cell(c.get('f1_ci95'))} "
                f"| {_cell(c.get('cost_ratio'))} {_cell(c.get('cost_ratio_ci95'))} "
                f"| < {_cell(c.get('cost_ratio_max'))} "
                f"| {_cell(c.get('p_holm'))} "
                f"| **{_cell(c.get('verdict'))}** |"
            )
    per_dialect = v2.get("per_dialect")
    if isinstance(per_dialect, list) and per_dialect:
        lines += [
            "",
            "| Unseen dialect (post-hoc breakdown) | `llm_only` F1 | `hybrid_jev_verified` F1 "
            "| `llm_only` USD/100 | `hybrid_chunked_verified` USD/100 "
            "| `hybrid_jev_verified` USD/100 | `jev / llm_only` cost |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for row in per_dialect:
            if not isinstance(row, dict):
                continue
            lines.append(
                f"| `{_cell(row.get('dialect'))}` "
                f"| {_cell(row.get('llm_only_f1'))} "
                f"| {_cell(row.get('hybrid_jev_verified_f1'))} "
                f"| ${_cell(row.get('llm_only_usd_per_100'))} "
                f"| ${_cell(row.get('hybrid_chunked_verified_usd_per_100'))} "
                f"| ${_cell(row.get('hybrid_jev_verified_usd_per_100'))} "
                f"| {_cell(row.get('jev_vs_llm_only_cost_ratio'))} |"
            )
    return "\n".join(lines) + "\n"


RENDERERS: dict[str, Callable[[Results], str]] = {
    "frontier": lambda results: frontier(results.evals),
    "frontier-summary": lambda results: frontier_summary(results.evals),
    "injection": lambda results: injection(results.evals),
    "injection-summary": injection_summary,
    "external": lambda results: external(results.evals),
    "hypotheses": lambda results: hypotheses(results.summary),
    "ingestion-benchmark": lambda results: ingestion_benchmark(results.benchmarks),
    "exploratory": lambda results: exploratory(results.exploratory),
    "v2-confirmatory": lambda results: v2_confirmatory(results.evals),
    "v2-hypotheses": lambda results: v2_hypotheses(results.summary),
}


def render(text: str, results: Results) -> str:
    names = BEGIN.findall(text)
    blocks = [m["name"] for m in BLOCK.finditer(text)]
    if names != blocks or len(names) != text.count("<!-- generated:end "):
        raise ReportError("every generated:begin NAME needs a matching generated:end NAME")
    unknown = sorted(set(names) - set(RENDERERS))
    if unknown:
        raise ReportError(f"unknown generated blocks {unknown}; known: {sorted(RENDERERS)}")

    def fill(match: re.Match[str]) -> str:
        return match[1] + RENDERERS[match["name"]](results) + match[4]

    return BLOCK.sub(fill, text)


def _svg_targets(results: Results) -> list[tuple[Path, str]]:
    targets = [(FRONTIER_SVG, render_svg(results.evals))]
    if any(r.split == "test_v2" for r in results.evals):
        targets.append((V2_ABLATION_SVG, render_v2_ablation_svg(results.evals)))
    return targets


def _doc_targets(root: Path) -> list[Path]:
    targets = [README]
    for candidate in (RESULTS_DOC, ADR_005_DOC):
        path = root / candidate
        if path.is_file() and "<!-- generated:begin " in path.read_text(encoding="utf-8"):
            targets.append(candidate)
    return targets


def _svg_drift(root: Path, results: Results) -> list[str]:
    diffs: list[str] = []
    for rel, expected in _svg_targets(results):
        path = root / rel
        current = path.read_text(encoding="utf-8") if path.is_file() else ""
        diffs.extend(
            difflib.unified_diff(
                current.splitlines(),
                expected.splitlines(),
                f"{rel} (committed)",
                f"{rel} (rendered from evals/results)",
                lineterm="",
            )
        )
    return diffs


def drift(root: Path) -> list[str]:
    """Unified diffs of README, docs/results.md, and charts against their rendering."""
    results = load_results(root)
    diffs: list[str] = []
    for rel in _doc_targets(root):
        current = (root / rel).read_text(encoding="utf-8")
        expected = render(current, results)
        diffs.extend(
            difflib.unified_diff(
                current.splitlines(),
                expected.splitlines(),
                f"{rel} (committed)",
                f"{rel} (rendered from evals/results)",
                lineterm="",
            )
        )
    diffs.extend(_svg_drift(root, results))
    return diffs


def write(root: Path) -> bool:
    """Re-render README, docs/results.md (if present), and charts in place."""
    results = load_results(root)
    changed = False
    for rel in _doc_targets(root):
        path = root / rel
        current = path.read_text(encoding="utf-8")
        expected = render(current, results)
        if expected != current:
            path.write_text(expected, encoding="utf-8")
            changed = True
    for rel, chart in _svg_targets(results):
        svg = root / rel
        if not svg.is_file() or svg.read_text(encoding="utf-8") != chart:
            svg.parent.mkdir(parents=True, exist_ok=True)
            svg.write_text(chart, encoding="utf-8")
            changed = True
    return changed
