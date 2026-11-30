"""The Pareto frontier chart: deterministic bytes, non-dominated points, split choice."""

from __future__ import annotations

from decimal import Decimal

from evals.runner import chart
from evals.runner.chart import Point, frontier_points, pareto, render_svg
from evals.runner.report import load_results
from tests.git_support import ROOT


def point(arm: str, f1: str, usd: str, model: str = "m") -> Point:
    return Point(model, arm, Decimal(f1), Decimal(usd))


def test_pareto_keeps_only_points_no_other_point_beats_on_both_axes() -> None:
    points = [
        point("deterministic", "0.90", "0"),
        point("hybrid", "0.95", "0.3"),
        point("hybrid_verified", "0.94", "0.3"),
        point("llm_only", "0.93", "1.0"),
        point("llm_only_verified", "0.97", "1.2"),
    ]
    assert [p.arm for p in pareto(points)] == ["deterministic", "hybrid", "llm_only_verified"]


def test_the_committed_chart_is_well_formed_deterministic_and_from_dev_until_sealed() -> None:
    evals = load_results(ROOT).evals
    svg = render_svg(evals)
    assert svg == render_svg(list(reversed(evals)))
    assert svg.startswith("<svg ")
    assert svg.endswith("</svg>\n")
    title, points = frontier_points(evals)
    assert title == "Sealed test split"
    assert {p.arm for p in points} == {
        "deterministic",
        "llm_only",
        "llm_only_verified",
        "hybrid",
        "hybrid_verified",
    }
    assert (ROOT / chart.FRONTIER_SVG).read_text(encoding="utf-8") == svg
    assert "prefers-color-scheme: dark" in svg


def test_an_empty_result_set_renders_a_labelled_empty_chart() -> None:
    svg = render_svg([])
    assert "No committed results yet" in svg
    assert svg.count("<svg ") == svg.count("</svg>") == 1
