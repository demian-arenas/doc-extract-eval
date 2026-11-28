"""README generated blocks and the drift check (AC #23)."""

from __future__ import annotations

from pathlib import Path

import pytest

from evals.cli import main
from evals.runner import report
from evals.runner.results import RESULTS, report_bytes
from evals.schemas import EvalReport
from tests.git_support import ROOT, Repo
from tests.unit.test_runner_results import fixture_report

README = """# Title

<!-- generated:begin frontier -->
stale
<!-- generated:end frontier -->

Prose stays as written.
"""
ROW = "| dev | `llm_only` | 1.000000 | 1.000000 | 1.000000 | replay | `dev-fixture` |"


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
