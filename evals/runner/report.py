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

from .chart import FRONTIER_SVG, render_svg
from .results import EXPLORATORY, RESULTS, load_result
from .run import RunSpec

README = Path("README.md")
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
    return (
        "ingest (`DocumentIR`)"
        if scale.endswith(("x", "-ingest"))
        else "scan (`count_workbook_cells`)"
    )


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
    ranks = sorted({order.index("scanner") + 1 for order in orders if "scanner" in order})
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
        + f"; the scanner ranks {'/'.join(map(str, ranks))} of {max(map(len, orders), default=0)}. "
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


RENDERERS: dict[str, Callable[[Results], str]] = {
    "frontier": lambda results: frontier(results.evals),
    "injection": lambda results: injection(results.evals),
    "external": lambda results: external(results.evals),
    "hypotheses": lambda results: hypotheses(results.summary),
    "ingestion-benchmark": lambda results: ingestion_benchmark(results.benchmarks),
    "exploratory": lambda results: exploratory(results.exploratory),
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


def _svg_drift(root: Path, results: Results) -> list[str]:
    path = root / FRONTIER_SVG
    current = path.read_text(encoding="utf-8") if path.is_file() else ""
    return list(
        difflib.unified_diff(
            current.splitlines(),
            render_svg(results.evals).splitlines(),
            f"{FRONTIER_SVG} (committed)",
            f"{FRONTIER_SVG} (rendered from evals/results)",
            lineterm="",
        )
    )


def drift(root: Path) -> list[str]:
    """Unified diffs of README and the chart against their rendering; empty when both match."""
    current = (root / README).read_text(encoding="utf-8")
    results = load_results(root)
    expected = render(current, results)
    return [
        *difflib.unified_diff(
            current.splitlines(),
            expected.splitlines(),
            "README.md (committed)",
            "README.md (rendered from evals/results)",
            lineterm="",
        ),
        *_svg_drift(root, results),
    ]


def write(root: Path) -> bool:
    """Re-render README and the frontier chart in place; True when either changed."""
    path = root / README
    current = path.read_text(encoding="utf-8")
    results = load_results(root)
    expected = render(current, results)
    if expected != current:
        path.write_text(expected, encoding="utf-8")
    svg = root / FRONTIER_SVG
    chart = render_svg(results.evals)
    chart_changed = not svg.is_file() or svg.read_text(encoding="utf-8") != chart
    if chart_changed:
        svg.parent.mkdir(parents=True, exist_ok=True)
        svg.write_text(chart, encoding="utf-8")
    return expected != current or chart_changed
