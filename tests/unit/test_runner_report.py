"""README generated blocks and the drift check (AC #23)."""

from __future__ import annotations

from pathlib import Path

import pytest

from evals.cli import main
from evals.runner import analyze, chart, report
from evals.runner.results import RESULTS, report_bytes
from evals.schemas import ArmMetrics, EvalReport, Metrics, Split, Stamp
from tests.git_support import ROOT, Repo
from tests.unit.test_analyze import M1, sealed_report, stamp
from tests.unit.test_runner_results import fixture_report

__all__ = ["stamp"]  # the shared report-stamp fixture

README = """# Title

<!-- generated:begin frontier -->
stale
<!-- generated:end frontier -->

Prose stays as written.
"""
ROW = (
    "| dev | `fixture-model` | `llm_only` | 1.000000 | 1.000000 | 1.000000 | replay "
    "| `dev-fixture` |"
)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    site = tmp_path / "site"
    site.mkdir()
    (site / "README.md").write_text(README, encoding="utf-8")
    return site


def add_result(root: Path, tmp_path: Path) -> None:
    repo = Repo(tmp_path / "repo")
    repo.commit("seed")
    result: EvalReport = fixture_report(repo.root)
    (root / RESULTS).mkdir(parents=True)
    (root / RESULTS / f"{result.report_id}.json").write_bytes(report_bytes(result))


def test_the_committed_readme_matches_its_rendering() -> None:
    assert report.drift(ROOT) == []


def test_rendering_fills_blocks_from_results_and_keeps_prose(root: Path, tmp_path: Path) -> None:
    assert report.drift(root) != []
    assert report.write(root) is True
    assert "_No committed results yet._" in (root / "README.md").read_text(encoding="utf-8")
    add_result(root, tmp_path)
    assert report.write(root) is True
    text = (root / "README.md").read_text(encoding="utf-8")
    assert ROW in text
    assert text.endswith("Prose stays as written.\n")
    assert report.drift(root) == []
    assert report.write(root) is False
    assert main(["report", "--check", "--root", str(root)]) == 0


def test_a_hand_edited_metric_fails_the_check(root: Path, tmp_path: Path) -> None:
    add_result(root, tmp_path)
    report.write(root)
    readme = root / "README.md"
    edited = ROW.replace("| 1.000000 | 1.000000 |", "| 0.990000 | 1.000000 |")
    readme.write_text(readme.read_text(encoding="utf-8").replace(ROW, edited), encoding="utf-8")
    diff = report.drift(root)
    assert f"-{edited}" in diff
    assert f"+{ROW}" in diff
    assert main(["report", "--check", "--root", str(root)]) == 1


@pytest.mark.parametrize(
    "text",
    [
        "<!-- generated:begin frontier -->\nno end\n",
        "<!-- generated:begin frontier -->\nx\n<!-- generated:end other -->\n",
        "<!-- generated:begin unknown -->\nx\n<!-- generated:end unknown -->\n",
    ],
)
def test_malformed_or_unknown_blocks_are_errors(root: Path, text: str) -> None:
    (root / "README.md").write_text(text, encoding="utf-8")
    with pytest.raises(report.ReportError):
        report.drift(root)
    assert main(["report", "--check", "--root", str(root)]) == 2


FULL_README = """# Title

<!-- generated:begin frontier -->
<!-- generated:end frontier -->

<!-- generated:begin hypotheses -->
<!-- generated:end hypotheses -->

<!-- generated:begin injection -->
<!-- generated:end injection -->

<!-- generated:begin external -->
<!-- generated:end external -->
"""


def scored(base: ArmMetrics, f1: str, usd: str, payloads: int = 0) -> ArmMetrics:
    injection = {"asr": "0.250000", "successes": 1, "payloads": payloads} if payloads else {}
    return base.model_copy(
        update={
            "f1": {
                **base.f1,
                "overall": {"f1": f1, "precision": f1, "recall": f1, "n_documents": 3},
            },
            "cost": {**base.cost, "usd_per_100_packages": usd},
            "injection": injection,
        }
    )


def full_results(root: Path, stamp: Stamp) -> list[EvalReport]:
    """Synthetic doubles of every committed result kind: sealed, twins, external, summary."""
    base = fixture_report(ROOT).metrics.arms["llm_only"]

    def make(rid: str, split: Split, arms: dict[str, ArmMetrics]) -> EvalReport:
        return EvalReport(
            report_id=rid, stamp=stamp, split=split, metrics=Metrics(arms=arms), contrasts=()
        )

    reports = [
        make(
            f"test__deterministic+llm_only+hybrid_verified__{M1}__delimited-omit__r0__b0.25",
            "test",
            {
                "deterministic": scored(base, "0.900000", "0.000000"),
                "llm_only": scored(base, "0.940000", "1.000000"),
                "hybrid_verified": scored(base, "0.960000", "0.300000"),
            },
        ),
        make(
            f"test__llm_only__{M1}__delimited-omit__r0__b0.25__n4",
            "test",
            {"llm_only": scored(base, "0.100000", "9.000000")},
        ),
        make(
            f"twins_test__llm_only__{M1}__none-inline__r0__b0.25",
            "twins_test",
            {"llm_only": scored(base, "0.900000", "1.000000", payloads=4)},
        ),
        make(
            f"external_q60__llm_only__{M1}__delimited__r0__b0.25",
            "external_q60",
            {"llm_only": scored(base, "0.700000", "2.000000")},
        ),
    ]
    results = root / RESULTS
    results.mkdir(parents=True)
    for result in reports:
        (results / f"{result.report_id}.json").write_bytes(report_bytes(result))
    summary = analyze.summarize(ROOT, [sealed_report(stamp)])
    (results / f"{summary.report_id}.json").write_bytes(report_bytes(summary))
    return reports


def test_full_sealed_and_external_results_render_every_block_and_the_chart(
    tmp_path: Path, stamp: Stamp
) -> None:
    (tmp_path / "README.md").write_text(FULL_README, encoding="utf-8")
    full_results(tmp_path, stamp)
    assert report.write(tmp_path) is True
    text = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert f"| test | `{M1}` | `hybrid_verified` | 0.960000 |" in text
    assert f"| twins_test | `{M1}` | none | inline | `llm_only` | 0.250000 | 1/4 |" in text
    assert f"| `{M1}` | `llm_only` | 0.700000 | 0.700000 | 0.700000 | 3 | 2.000000 |" in text
    assert "external_q60" not in text.split("<!-- generated:end frontier -->")[0]
    assert f"| H1 | `{M1}` | evaluated | confirmed |" in text
    assert "| H4 | `n/a` | not_run | not_run |" in text  # no model holds M2 yet
    assert "**Threats to validity.** The same author wrote the generator" in text
    svg = (tmp_path / chart.FRONTIER_SVG).read_text(encoding="utf-8")
    assert "Cost-quality frontier: Sealed test split" in svg
    assert "USD/100 9.000000" not in svg  # the truncated run is not plotted
    assert report.drift(tmp_path) == []
    assert main(["report", "--check", "--root", str(tmp_path)]) == 0
    (tmp_path / chart.FRONTIER_SVG).write_text(svg.replace("0.96", "0.99"), encoding="utf-8")
    assert any("frontier.svg" in line for line in report.drift(tmp_path))
    assert main(["report", "--check", "--root", str(tmp_path)]) == 1


def test_blocks_without_their_results_render_placeholders(root: Path) -> None:
    (root / "README.md").write_text(FULL_README, encoding="utf-8")
    report.write(root)
    text = (root / "README.md").read_text(encoding="utf-8")
    assert "_Pending: the confirmatory H1-H5 analysis" in text
    assert "_No committed injection results yet" in text
    assert "_No committed external-track results yet" in text
    assert "No committed results yet" in (root / chart.FRONTIER_SVG).read_text(encoding="utf-8")
