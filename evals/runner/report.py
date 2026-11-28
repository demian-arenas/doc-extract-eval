"""README generated blocks, rendered from `evals/results/*.json` (ADR-002 §4 drift check).

A block is the text between ``<!-- generated:begin NAME -->`` and
``<!-- generated:end NAME -->``. `render` rewrites every block from the
committed results; `drift` reports any block whose text differs, so a
hand-edited metric fails the check.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path

from pydantic import JsonValue

from evals.schemas import EvalReport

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


def eval_reports(root: Path) -> list[EvalReport]:
    reports = []
    for path in sorted((root / RESULTS).glob("*.json")):
        data = json.loads(path.read_bytes())
        if "measurements" not in data:
            reports.append(EvalReport.model_validate(data))
    return reports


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


RENDERERS: dict[str, Callable[[Sequence[EvalReport]], str]] = {"frontier": frontier}


def render(text: str, reports: Sequence[EvalReport]) -> str:
    names = BEGIN.findall(text)
    blocks = [m["name"] for m in BLOCK.finditer(text)]
    if names != blocks or len(names) != text.count("<!-- generated:end "):
        raise ReportError("every generated:begin NAME needs a matching generated:end NAME")
    unknown = sorted(set(names) - set(RENDERERS))
    if unknown:
        raise ReportError(f"unknown generated blocks {unknown}; known: {sorted(RENDERERS)}")

    def fill(match: re.Match[str]) -> str:
        return match[1] + RENDERERS[match["name"]](reports) + match[4]

    return BLOCK.sub(fill, text)


def drift(root: Path) -> list[str]:
    """A unified diff of README against its rendering; empty when they match."""
    current = (root / README).read_text(encoding="utf-8")
    expected = render(current, eval_reports(root))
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
    expected = render(current, eval_reports(root))
    if expected != current:
        path.write_text(expected, encoding="utf-8")
    return expected != current
