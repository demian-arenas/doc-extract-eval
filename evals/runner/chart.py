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
V2_ABLATION_SVG = Path("docs/assets/v2_ablation.svg")
WIDTH, HEIGHT = 740, 440
LEFT, RIGHT, TOP, BOTTOM = 64, 196, 56, 52
LABEL_GAP = 15  # minimum vertical distance between direct labels, px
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
    coords: dict[Point, tuple[float, float]] = {
        p: (sx(float(p.usd_per_100)), sy(float(p.f1))) for p in points
    }
    # Separate coincident paired markers (unverified vs verified share identical cost) slightly
    # on x so both shapes stay cleanly visible without changing any underlying metric value.
    placed_xy: dict[Point, tuple[float, float]] = {}
    for p in points:
        x, y = coords[p]
        close = [
            q
            for q in points
            if q != p and abs(coords[q][0] - x) < 2.0 and abs(coords[q][1] - y) < 12.0
        ]
        if close:
            x += 4.0 if p.arm.endswith("_verified") else -4.0
        placed_xy[p] = (x, y)
    labels = []
    for p in points:
        x, y = placed_xy[p]
        css = "rules" if p.model == RULES else f"s{colors[p.model]}"
        tip = escape(f"{p.model} {p.arm}: F1 {p.f1}, USD/100 {p.usd_per_100}")
        out.append(f"<g><title>{tip}</title>{_marker(MARKERS.get(p.arm, 'circle'), x, y, css)}</g>")
        if p in labelled:
            name = p.arm if len(models) <= 1 or p.model == RULES else f"{p.arm} ({p.model})"
            labels.append((x, y, name))
    placed = _spread([y + 4 for _, y, _ in labels], TOP + 6, TOP + plot_h - 4)
    for (x, _, name), ly in zip(labels, placed, strict=True):
        if x > LEFT + plot_w * 0.55:  # right half: the label sits left of its point
            anchor = f'x="{_fmt(x - 16)}" text-anchor="end"'
        else:
            anchor = f'x="{_fmt(x + 16)}"'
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


def render_v2_ablation_svg(reports: Sequence[EvalReport]) -> str:
    """Two-panel confirmatory v2 chart on unseen dialects I-L (`test_v2`; ADR-005).

    Left panel: per-dialect Field F1 (`llm_only`, `hybrid_chunked_verified`, `hybrid_jev`,
    `hybrid_jev_verified`). Right panel: per-dialect USD per 100 packages showing zero-shot
    savings on I/J/K (20-37%) vs safe System-2 fallback on decoy dialect L (91.5%).
    """
    v2_arms: dict[str, tuple[dict[str, float], dict[str, float]]] = {}
    for report in sorted(reports, key=lambda r: r.report_id):
        if report.split != "test_v2":
            continue
        for arm, metrics in report.metrics.arms.items():
            per_d = metrics.f1.get("per_dialect")
            tables = metrics.f1.get("package_tables")
            if not isinstance(per_d, dict) or not isinstance(tables, dict):
                continue
            f1_by_d: dict[str, float] = {}
            for d in ("I", "J", "K", "L"):
                entry = per_d.get(d)
                if isinstance(entry, dict) and "f1" in entry:
                    f1_by_d[d] = float(str(entry["f1"]))
            usd_by_d: dict[str, float] = {}
            for d in ("I", "J", "K", "L"):
                vals = [
                    float(str(v["llm_usd"]))
                    for k, v in tables.items()
                    if isinstance(v, dict) and f"-{d}-" in k and "llm_usd" in v
                ]
                usd_by_d[d] = (sum(vals) / len(vals) * 100.0) if vals else 0.0
            v2_arms[arm] = (f1_by_d, usd_by_d)

    w, h = 760, 370
    series = (
        ("llm_only", "llm_only", "s0"),
        ("hybrid_chunked_verified", "hybrid_chunked_verified", "s1"),
        ("hybrid_jev_verified", "hybrid_jev_verified", "s2"),
    )
    dialects = ("I", "J", "K", "L")
    d_labels = {"I": "I (transp.)", "J": "J (merged)", "K": "K (German)", "L": "L (decoy)"}
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
        f'width="{w}" height="{h}" role="img" aria-labelledby="t2 d2">',
        '<title id="t2">Confirmatory v2 generalization on unseen dialects I-L (test_v2)</title>',
        '<desc id="d2">Per-dialect Field F1 and USD per 100 packages across unseen dialects I-L '
        "with frozen jev.py (ADR-005). Deterministic baseline is 0.000 on all four "
        "dialects.</desc>",
        "<style>",
        ":root{--surface:#ffffff;--ink:#191919;--muted:#666666;--grid:#e6e6e6}",
        ".s0{fill:#257de0}.s1{fill:#f47230}.s2{fill:#00b894}",
        "@media (prefers-color-scheme: dark){:root{--surface:#191919;--ink:#efefef;"
        "--muted:#9c9c9c;--grid:#333333}.s0{fill:#338ced}.s1{fill:#e76624}.s2{fill:#00a888}}",
        "text{font-family:system-ui,-apple-system,'Segoe UI',sans-serif;fill:var(--ink)}",
        ".muted{fill:var(--muted)}.grid{stroke:var(--grid);stroke-width:1}",
        ".axis{stroke:var(--muted);stroke-width:1}",
        "</style>",
        f'<rect width="{w}" height="{h}" fill="var(--surface)"/>',
        '<text x="48" y="24" font-size="14" font-weight="600">'
        "Confirmatory v2 on unseen dialects I–L (frozen jev.py; ADR-005)</text>",
        '<text x="48" y="42" font-size="11" class="muted">'
        "Frozen deterministic baseline = 0.000 F1 on all four dialects. "
        "Cost sums System-1 + System-2 USD per 100 packages.</text>",
    ]
    # Legend row
    lx = 48
    for _, label, css in series:
        out.append(f'<rect class="{css}" x="{lx}" y="52" width="10" height="10" rx="2"/>')
        out.append(f'<text x="{lx + 15}" y="61" font-size="11">{escape(label)}</text>')
        lx += 168 if len(label) > 15 else 108

    # Panel geometry (bar charts start at 0.00 so bar heights stay proportional)
    top, bottom = 92, 54
    plot_h = h - top - bottom
    panels = (
        ("Field micro-F1", 48, 308, 0.00, 1.00, (0.0, 0.2, 0.4, 0.6, 0.8, 1.0), 0),
        ("USD per 100 packages", 424, 308, 0.0, 2.50, (0.0, 0.5, 1.0, 1.5, 2.0, 2.5), 1),
    )
    for title, x0, pw, y_min, y_max, ticks, idx in panels:
        out.append(
            f'<text x="{x0 + pw / 2:.1f}" y="{top - 10}" font-size="12" font-weight="600" '
            f'text-anchor="middle">{escape(title)}</text>'
        )
        for v in ticks:
            yy = top + (1.0 - (v - y_min) / (y_max - y_min)) * plot_h
            out.append(
                f'<line class="grid" x1="{x0}" x2="{x0 + pw}" y1="{_fmt(yy)}" y2="{_fmt(yy)}"/>'
            )
            lbl = f"{v:.2f}" if idx == 0 else f"${v:.1f}"
            out.append(
                f'<text x="{x0 - 6}" y="{_fmt(yy + 4)}" font-size="10" text-anchor="end" '
                f'class="muted">{lbl}</text>'
            )
        out.append(
            f'<line class="axis" x1="{x0}" x2="{x0 + pw}" y1="{top + plot_h}" y2="{top + plot_h}"/>'
        )
        group_w = pw / len(dialects)
        bar_w = 18.0
        gap = 3.0
        total_bars_w = len(series) * bar_w + (len(series) - 1) * gap
        for di, d in enumerate(dialects):
            gx = x0 + di * group_w + (group_w - total_bars_w) / 2.0
            out.append(
                f'<text x="{_fmt(x0 + (di + 0.5) * group_w)}" y="{top + plot_h + 18}" '
                f'font-size="10.5" text-anchor="middle" class="muted">{d_labels[d]}</text>'
            )
            for si, (arm_key, _, css) in enumerate(series):
                val = v2_arms.get(arm_key, ({}, {}))[idx].get(d, 0.0)
                clamped = max(y_min, min(y_max, val))
                bh = (clamped - y_min) / (y_max - y_min) * plot_h
                bx = gx + si * (bar_w + gap)
                by = top + plot_h - bh
                tip = f"{d} {arm_key}: {val:.4f}" if idx == 0 else f"{d} {arm_key}: ${val:.2f}/100"
                out.append(
                    f"<g><title>{escape(tip)}</title>"
                    f'<rect class="{css}" x="{_fmt(bx)}" y="{_fmt(by)}" '
                    f'width="{_fmt(bar_w)}" height="{_fmt(max(bh, 1.0))}" rx="2"/></g>'
                )
    out.append("</svg>")
    return "\n".join(out) + "\n"
