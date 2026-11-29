"""The Pareto frontier chart, `docs/assets/frontier.svg`, rendered from `evals/results/`.

Field F1 against LLM USD per 100 packages, one point per (model, arm). It plots
the sealed `test` reports once they are committed (all arms on M1-M3) and the
dev reports until then. Points that no other point beats on both axes (lower
cost and higher F1) are joined by the frontier step line. The SVG is pure
Python with fixed number formatting, so the same results always give the same
bytes and `report --check` catches a hand-edited chart.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from html import escape
from pathlib import Path

from evals.schemas import EvalReport

from .run import RunSpec

FRONTIER_SVG = Path("docs/assets/frontier.svg")
WIDTH, HEIGHT = 720, 440
LEFT, RIGHT, TOP, BOTTOM = 64, 176, 56, 52
LABEL_GAP = 14  # minimum vertical distance between direct labels, px
DIRECT_LABELS_MAX = 6  # beyond this many points, only the frontier is labelled
# Categorical slots 1-3 of the reference palette (validated all-pairs in both modes).
SERIES_LIGHT = ("#257de0", "#f47230", "#00b894")
SERIES_DARK = ("#338ced", "#e76624", "#00a888")
MARKERS = {
    "deterministic": "square",
    "llm_only": "circle",
    "llm_only_verified": "ring",
    "hybrid": "triangle",
    "hybrid_verified": "diamond",
}
RULES = "rules only"  # the deterministic arm calls no model


@dataclass(frozen=True)
class Point:
    model: str
    arm: str
    f1: Decimal
    usd_per_100: Decimal


def _cell_ok(spec: RunSpec) -> bool:
    return (
        spec.limit is None
        and spec.subset is None
        and spec.repeat == 0
        and (spec.framing, spec.hidden) == ("delimited", "omit")
    )


def frontier_points(reports: Sequence[EvalReport]) -> tuple[str, list[Point]]:
    """The plotted split's title and its points: sealed `test` if committed, else `dev`."""
    for split, title in (("test", "Sealed test split"), ("dev", "Dev split")):
        points: dict[tuple[str, str], Point] = {}
        for report in sorted(reports, key=lambda r: r.report_id):
            if report.split != split:
                continue
            try:
                spec = RunSpec.from_report_id(report.report_id)
            except ValueError:
                continue
            if not _cell_ok(spec):
                continue
            for arm, metrics in sorted(report.metrics.arms.items()):
                overall, cost = metrics.f1.get("overall"), metrics.cost.get("usd_per_100_packages")
                if not isinstance(overall, dict) or cost is None:
                    continue
                model = RULES if arm == "deterministic" else spec.model
                points.setdefault(
                    (model, arm),
                    Point(model, arm, Decimal(str(overall["f1"])), Decimal(str(cost))),
                )
        if points:
            return title, sorted(
                points.values(), key=lambda p: (p.usd_per_100, -p.f1, p.model, p.arm)
            )
    return "No results yet", []


def pareto(points: Sequence[Point]) -> list[Point]:
    """The non-dominated points, cheapest first: each beats every cheaper one on F1."""
    front: list[Point] = []
    for point in sorted(points, key=lambda p: (p.usd_per_100, -p.f1)):
        if not front or point.f1 > front[-1].f1:
            front.append(point)
    return front


def _nice_step(span: float, ticks: int) -> float:
    raw = span / ticks
    magnitude = 10.0 ** math.floor(math.log10(raw))
    for factor in (1.0, 2.0, 2.5, 5.0, 10.0):
        if raw <= factor * magnitude:
            return factor * magnitude
    return 10 * magnitude


def _ticks(low: float, high: float, ticks: int) -> list[float]:
    step = _nice_step(max(high - low, 1e-9), ticks)
    start = math.floor(low / step) * step
    values = [round(start, 10)]
    while values[-1] < high - step * 1e-9:  # the last tick reaches or passes ``high``
        values.append(round(start + len(values) * step, 10))
    return values


def _fmt(value: float) -> str:
    return f"{value:.1f}"


def _tick_label(value: float, step: float) -> str:
    decimals = max(0, -math.floor(math.log10(step))) if step < 1 else 0
    decimals += 1 if round(step / 10**-decimals, 6) % 1 else 0
    return f"{value:.{decimals}f}"


def _marker(kind: str, x: float, y: float, css: str) -> str:
    if kind == "square":
        corner = f'x="{_fmt(x - 5)}" y="{_fmt(y - 5)}"'
        return f'<rect class="{css}" {corner} width="10" height="10" rx="2"/>'
    if kind == "triangle":
        pts = (
            f"{_fmt(x)},{_fmt(y - 6.5)} {_fmt(x + 6)},{_fmt(y + 4.5)} {_fmt(x - 6)},{_fmt(y + 4.5)}"
        )
        return f'<polygon class="{css}" points="{pts}"/>'
    if kind == "diamond":
        pts = " ".join(
            f"{_fmt(px)},{_fmt(py)}"
            for px, py in ((x, y - 6.5), (x + 6.5, y), (x, y + 6.5), (x - 6.5, y))
        )
        return f'<polygon class="{css}" points="{pts}"/>'
    if kind == "ring":
        return f'<circle class="{css} ring" cx="{_fmt(x)}" cy="{_fmt(y)}" r="5"/>'
    return f'<circle class="{css}" cx="{_fmt(x)}" cy="{_fmt(y)}" r="5.5"/>'


def _spread(wanted: list[float], low: float, high: float) -> list[float]:
    """Label y positions at least LABEL_GAP apart, as close to ``wanted`` as the order allows."""
    order = sorted(range(len(wanted)), key=lambda i: wanted[i])
    placed = [0.0] * len(wanted)
    previous = low - LABEL_GAP
    for i in order:
        placed[i] = max(wanted[i], previous + LABEL_GAP)
        previous = placed[i]
    overflow = previous - high
    if overflow > 0:
        for i in order:
            placed[i] -= overflow
    return placed


def render_svg(reports: Sequence[EvalReport]) -> str:
    title, points = frontier_points(reports)
    models = sorted({p.model for p in points if p.model != RULES})  # color follows the name
    colors = {m: n % len(SERIES_LIGHT) for n, m in enumerate(models)}
    plot_w, plot_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM
    costs = [float(p.usd_per_100) for p in points] or [1.0]
    f1s = [float(p.f1) for p in points] or [1.0]
    x_ticks = _ticks(0.0, max(costs) * 1.08 or 1.0, 5)
    y_low = math.floor(min(f1s) * 20 - 0.5) / 20
    y_ticks = _ticks(min(y_low, 0.95), 1.0, 5)
    x0, x1 = x_ticks[0], x_ticks[-1]
    y0, y1 = y_ticks[0], max(y_ticks[-1], 1.0)

    def sx(v: float) -> float:
        return LEFT + (v - x0) / (x1 - x0) * plot_w

    def sy(v: float) -> float:
        return TOP + (1 - (v - y0) / (y1 - y0)) * plot_h

    light = "".join(f".s{n}{{fill:{c};stroke:{c}}}" for n, c in enumerate(SERIES_LIGHT))
    dark = "".join(f".s{n}{{fill:{c};stroke:{c}}}" for n, c in enumerate(SERIES_DARK))
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" '
        f'width="{WIDTH}" height="{HEIGHT}" role="img" aria-labelledby="t d">',
        f'<title id="t">Cost-quality frontier: {escape(title)}</title>',
        '<desc id="d">Field micro-F1 against LLM USD per 100 packages, one point per model and '
        "arm; the step line joins the points no other point beats on both axes. The README "
        "frontier table lists the same values.</desc>",
        "<style>",
        ":root{--surface:#ffffff;--ink:#191919;--muted:#666666;--grid:#e6e6e6;--rules:#666666}",
        f"{light}.rules,.key{{fill:var(--rules);stroke:var(--rules)}}",
        "@media (prefers-color-scheme: dark){:root{--surface:#191919;--ink:#efefef;"
        f"--muted:#9c9c9c;--grid:#333333;--rules:#9c9c9c}}{dark}}}",
        "text{font-family:system-ui,-apple-system,'Segoe UI',sans-serif;fill:var(--ink)}",
        ".muted{fill:var(--muted)}.grid{stroke:var(--grid);stroke-width:1}",
        ".axis{stroke:var(--muted);stroke-width:1}.ring{fill:var(--surface);stroke-width:2}",
        ".front{fill:none;stroke:var(--muted);stroke-width:2;stroke-dasharray:6 4}",
        "circle,rect,polygon{stroke-width:0}circle.ring{stroke-width:2}",
        "</style>",
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="var(--surface)"/>',
        f'<text x="{LEFT}" y="24" font-size="15" font-weight="600">'
        f"Cost-quality frontier: {escape(title)}</text>",
    ]
    subtitle = (
        f"Model: {escape(models[0])}. Shape: arm."
        if len(models) == 1
        else "Color: model. Shape: arm."
    )
    out.append(f'<text x="{LEFT}" y="42" font-size="12" class="muted">{subtitle}</text>')
    x_step = x_ticks[1] - x_ticks[0] if len(x_ticks) > 1 else 1.0
    y_step = y_ticks[1] - y_ticks[0] if len(y_ticks) > 1 else 0.05
    for v in y_ticks:
        y = sy(v)
        out.append(
            f'<line class="grid" x1="{LEFT}" x2="{LEFT + plot_w}" y1="{_fmt(y)}" y2="{_fmt(y)}"/>'
        )
        out.append(
            f'<text x="{LEFT - 8}" y="{_fmt(y + 4)}" font-size="11" text-anchor="end" '
            f'class="muted">{_tick_label(v, y_step)}</text>'
        )
    for v in x_ticks:
        x = sx(v)
        out.append(
            f'<text x="{_fmt(x)}" y="{TOP + plot_h + 18}" font-size="11" text-anchor="middle" '
            f'class="muted">{_tick_label(v, x_step)}</text>'
        )
    out += [
        f'<line class="axis" x1="{LEFT}" x2="{LEFT + plot_w}" '
        f'y1="{TOP + plot_h}" y2="{TOP + plot_h}"/>',
        f'<text x="{LEFT + plot_w / 2:.1f}" y="{HEIGHT - 12}" font-size="12" text-anchor="middle" '
        'class="muted">LLM USD per 100 packages</text>',
        f'<text x="16" y="{TOP + plot_h / 2:.1f}" font-size="12" text-anchor="middle" '
        'class="muted" '
        f'transform="rotate(-90 16 {TOP + plot_h / 2:.1f})">Field micro-F1</text>',
    ]
    front = pareto(points)
    if len(front) > 1:
        path = [f"M{_fmt(sx(float(front[0].usd_per_100)))},{_fmt(sy(float(front[0].f1)))}"]
        for p in front[1:]:
            path.append(f"H{_fmt(sx(float(p.usd_per_100)))}V{_fmt(sy(float(p.f1)))}")
        out.append(f'<path class="front" d="{"".join(path)}"/>')
    # Direct labels: every point while few, else only the frontier (the legend names the rest).
    labelled = set(points if len(points) <= DIRECT_LABELS_MAX else front)
    labels = []
    for p in points:
        x, y = sx(float(p.usd_per_100)), sy(float(p.f1))
        css = "rules" if p.model == RULES else f"s{colors[p.model]}"
        tip = escape(f"{p.model} {p.arm}: F1 {p.f1}, USD/100 {p.usd_per_100}")
        out.append(f"<g><title>{tip}</title>{_marker(MARKERS.get(p.arm, 'circle'), x, y, css)}</g>")
        if p in labelled:
            name = p.arm if len(models) <= 1 or p.model == RULES else f"{p.arm} ({p.model})"
            labels.append((x, y, name))
    placed = _spread([y + 4 for _, y, _ in labels], TOP + 4, TOP + plot_h)
    for (x, _, name), ly in zip(labels, placed, strict=True):
        if x > LEFT + plot_w * 0.6:  # right half: the label sits left of its point
            anchor = f'x="{_fmt(x - 10)}" text-anchor="end"'
        else:
            anchor = f'x="{_fmt(x + 10)}"'
        out.append(f'<text {anchor} y="{_fmt(ly)}" font-size="11">{escape(name)}</text>')
    lx, ly = WIDTH - RIGHT + 24, TOP + 8
    if len(models) > 1:
        for model in models:
            out.append(_marker("circle", lx, ly, f"s{colors[model]}"))
            out.append(
                f'<text x="{lx + 10}" y="{_fmt(ly + 4)}" font-size="11">{escape(model)}</text>'
            )
            ly += 18
        ly += 10
    present = {p.arm for p in points}
    for arm in [a for a in MARKERS if a in present] + sorted(present - set(MARKERS)):
        out.append(_marker(MARKERS.get(arm, "circle"), lx, ly, "key"))
        out.append(f'<text x="{lx + 10}" y="{_fmt(ly + 4)}" font-size="11">{escape(arm)}</text>')
        ly += 18
    if not points:
        out.append(
            f'<text x="{LEFT + plot_w / 2:.1f}" y="{TOP + plot_h / 2:.1f}" font-size="13" '
            'text-anchor="middle" class="muted">No committed results yet</text>'
        )
    out.append("</svg>")
    return "\n".join(out) + "\n"
