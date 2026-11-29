"""README generated blocks, rendered from `evals/results/*.json` (ADR-002 §4 drift check).

A block is the text between ``<!-- generated:begin NAME -->`` and
``<!-- generated:end NAME -->``. `render` rewrites every block from the
committed results; `drift` reports any block whose text differs, so a
hand-edited metric fails the check. The ``frontier`` block renders the
`EvalReport`s; the ``ingestion-benchmark`` block renders the `BenchmarkReport`
of SPEC §6.8, including its speed ranking.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from pydantic import JsonValue

from evals.schemas import BenchmarkReport, BenchMeasurement, EvalReport

from .results import RESULTS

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


def load_results(root: Path) -> Results:
    evals, benchmarks = [], []
    for path in sorted((root / RESULTS).glob("*.json")):
        data = json.loads(path.read_bytes())
        if "measurements" in data:
            benchmarks.append(BenchmarkReport.model_validate(data))
        else:
            evals.append(EvalReport.model_validate(data))
    return Results(tuple(evals), tuple(benchmarks))


def _get(block: dict[str, JsonValue], *keys: str) -> str:
    value: JsonValue = block
    for key in keys:
        if not isinstance(value, dict) or key not in value:
            return "n/a"
        value = value[key]
    return str(value)


def frontier(reports: Sequence[EvalReport]) -> str:
    """Pooled field F1 against LLM cost, one row per (split, arm, report)."""
    if not reports:
        return "_No committed results yet._\n"
    lines = [
        "| Split | Arm | Field F1 | Row recall | USD per 100 packages | Mode | Result |",
        "|---|---|---|---|---|---|---|",
    ]
    for report in sorted(reports, key=lambda r: (r.split, r.report_id)):
        for arm, metrics in sorted(report.metrics.arms.items()):
            lines.append(
                f"| {report.split} | `{arm}` | {_get(metrics.f1, 'overall', 'f1')} "
                f"| {_get(metrics.f1, 'rows', 'recall')} "
                f"| {_get(metrics.cost, 'usd_per_100_packages')} "
                f"| {report.stamp.provider_mode} | `{report.report_id}` |"
            )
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


def _pivot(
    report: BenchmarkReport, title: str, cell: Callable[[BenchMeasurement], str]
) -> list[str]:
    by_key = {(m.scale, m.implementation): m for m in report.measurements}
    scales = list(dict.fromkeys(m.scale for m in report.measurements))
    present = {m.implementation for m in report.measurements}
    names = [n for n in IMPLEMENTATIONS if n in present] + sorted(present - set(IMPLEMENTATIONS))
    lines = [
        f"| {title} | Cells | " + " | ".join(f"`{n}`" for n in names) + " |",
        "|---|---|" + "---|" * len(names),
    ]
    for scale in scales:
        cells = by_key[(scale, "scanner")].cells if (scale, "scanner") in by_key else "n/a"
        values = [cell(by_key[(scale, n)]) if (scale, n) in by_key else "n/a" for n in names]
        lines.append(f"| {scale} | {cells} | " + " | ".join(values) + " |")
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
    dense = [scale for scale in rss if not scale.endswith("x")]

    def rise(scales: Sequence[str]) -> str:
        if len(scales) < 2:
            return "n/a"
        return f"{_mib(rss[scales[-1]] - rss[scales[0]])} MiB from {scales[0]} to {scales[-1]}"

    return (
        "Fastest by median work time at every measured scale: "
        + ", ".join(f"`{name}`" for name in fastest)
        + f"; the scanner ranks {'/'.join(map(str, ranks))} of {max(map(len, orders), default=0)}. "
        + f"Scanner peak RSS rises {rise(padding)} padding and {rise(dense)} value-dense cells."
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


RENDERERS: dict[str, Callable[[Results], str]] = {
    "frontier": lambda results: frontier(results.evals),
    "ingestion-benchmark": lambda results: ingestion_benchmark(results.benchmarks),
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


def drift(root: Path) -> list[str]:
    """A unified diff of README against its rendering; empty when they match."""
    current = (root / README).read_text(encoding="utf-8")
    expected = render(current, load_results(root))
    return list(
        difflib.unified_diff(
            current.splitlines(),
            expected.splitlines(),
            "README.md (committed)",
            "README.md (rendered from evals/results)",
            lineterm="",
        )
    )


def write(root: Path) -> bool:
    """Re-render README in place; True when it changed."""
    path = root / README
    current = path.read_text(encoding="utf-8")
    expected = render(current, load_results(root))
    if expected != current:
        path.write_text(expected, encoding="utf-8")
    return expected != current
