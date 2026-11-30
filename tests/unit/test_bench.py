"""The benchmark plan, statistics, stamp, and result gate (SPEC §6.8; AC #17, #23)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from doc_extract_eval.ingestion import IngestionLimits
from evals.bench.ingest import (
    IMPLEMENTATIONS,
    BenchmarkError,
    Case,
    Outcome,
    Trial,
    bench_stamp,
    plan,
    quantile,
    ranking_notes,
    run_trial,
    speed_ranking,
    summarize,
)
from evals.cli import main
from evals.runner.results import RESULTS, report_bytes, verify_results
from evals.schemas import BenchEnvironment, BenchmarkReport
from tests.git_support import Repo
from tests.ooxml_support import one_sheet

PADDING = Case("perf-padding-1x", "padding", "1x", Path("p.xlsx"))
DENSE = Case("dense-100k", "dense", "100k", Path("d.xlsx"))


def outcome(impl: str, case: Case, work_ms: int, rss_mb: int, cells: int = 10) -> Outcome:
    return Outcome(
        Trial(impl, case, False),
        cells=cells,
        peak_rss_bytes=rss_mb * 10**6,
        base_rss_bytes=10**7,
        work_ns=work_ms * 10**6,
        process_ns=(work_ms + 50) * 10**6,
    )


def test_plan_runs_one_warm_up_each_then_shuffled_trials() -> None:
    trials = plan([PADDING, DENSE], IMPLEMENTATIONS)
    warmups, measured = trials[:10], trials[10:]
    assert all(t.warmup for t in warmups)
    assert {(t.implementation, t.case.name) for t in warmups} == {
        (impl, case.name) for impl in IMPLEMENTATIONS for case in (PADDING, DENSE)
    }
    assert not any(t.warmup for t in measured)
    assert len(measured) == len(IMPLEMENTATIONS) * (7 + 5)
    assert measured == plan([PADDING, DENSE], IMPLEMENTATIONS)[10:]  # seed 0 is fixed
    assert measured != plan([PADDING, DENSE], IMPLEMENTATIONS, seed=1)[10:]
    grouped = sorted(measured, key=lambda t: (t.case.name, t.implementation))
    assert measured != grouped  # interleaved across implementations and scales


def test_quantiles_interpolate_linearly() -> None:
    values = [7, 1, 5, 3, 2, 6, 4]
    assert quantile(values, Fraction(1, 2)) == 4
    assert quantile(values, Fraction(1, 4)) == Fraction(5, 2)
    assert quantile(values, Fraction(3, 4)) == Fraction(11, 2)
    assert quantile([9], Fraction(3, 4)) == 9


def test_summary_reports_medians_iqrs_and_an_honest_ranking() -> None:
    outcomes = [outcome("scanner", PADDING, ms, 20) for ms in (100, 101, 102, 103, 104, 105, 106)]
    outcomes += [outcome("python-calamine", PADDING, ms, 21) for ms in (30, 31, 32, 33, 34, 35, 36)]
    outcomes.append(Outcome(Trial("scanner", PADDING, True), 10, 99 * 10**6, 0, 9999, 0))
    scanner, calamine = summarize(outcomes)
    assert (scanner.implementation, scanner.scale, scanner.trials) == ("scanner", "1x", 7)
    assert scanner.peak_rss_bytes_median == 20 * 10**6
    assert scanner.peak_rss_bytes_iqr == 0
    assert (scanner.work_ms_median, scanner.work_ms_iqr) == (Decimal("103.0"), Decimal("3.0"))
    assert scanner.process_ms_median == Decimal("153.0")
    ranking = speed_ranking([scanner, calamine])
    assert ranking == {"1x": ("python-calamine", "scanner")}
    assert ranking_notes(ranking) == (
        "1x: faster than the scanner by median work time: python-calamine",
    )


def test_summary_refuses_trials_that_disagree_on_cells() -> None:
    with pytest.raises(BenchmarkError, match="cell counts differ"):
        summarize([outcome("scanner", DENSE, 5, 20, cells=1), outcome("scanner", DENSE, 5, 20, 2)])


def test_a_scanner_trial_runs_in_a_fresh_subprocess(tmp_path: Path) -> None:
    path = tmp_path / "quote.xlsx"
    path.write_bytes(one_sheet('<row r="1"><c r="A1"><v>1</v></c><c r="B1"><f>A1</f></c></row>'))
    for case in (Case("q", "padding", "1x", path), Case("q", "dense", "100k", path)):
        result = run_trial(Trial("scanner", case, False), IngestionLimits())
        assert result.cells == 2
        assert result.peak_rss_bytes >= result.base_rss_bytes > 0
        assert result.process_ns > result.work_ns > 0
    missing = Case("q", "dense", "1x", tmp_path / "missing.xlsx")
    with pytest.raises(BenchmarkError, match="failed"):
        run_trial(Trial("scanner", missing, False), IngestionLimits())


def benchmark_report(root: Path) -> BenchmarkReport:
    labels: list[dict[str, object]] = [{"name": "dense-100k", "kind": "dense", "bytes": 1}]
    outcomes = [outcome("scanner", DENSE, 5, 20)]
    return BenchmarkReport(
        report_id="ingestion-benchmark",
        stamp=bench_stamp(root, labels, outcomes, set()).model_copy(
            update={"created_at": datetime(2026, 11, 28, tzinfo=UTC)}
        ),
        environment=BenchEnvironment(
            hardware="test", os="test", python="3.12", expat="2.7", zlib="1.2"
        ),
        measurements=tuple(summarize(outcomes)),
    )


def test_benchmark_stamp_is_machine_dependent_and_costless(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    repo.commit("seed")
    stamp = benchmark_report(repo.root).stamp
    assert stamp.reproducible_offline == "machine-dependent"
    assert not stamp.git_dirty
    assert stamp.provider_mode == "deterministic"
    assert stamp.cost_usd == Decimal(0)
    assert stamp.n_packages == 1
    # The archive byte size depends on zlib, so it stays out of the dataset hash.
    other = bench_stamp(repo.root, [{"name": "dense-100k", "kind": "dense", "bytes": 2}], [], set())
    assert other.dataset_manifest_sha == stamp.dataset_manifest_sha


def test_verify_results_requires_benchmarks_to_be_machine_dependent(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    repo.commit("seed")
    report = benchmark_report(repo.root)
    repo.write(RESULTS / "ingestion-benchmark.json", report_bytes(report).decode())
    stamped_true = report.model_copy(
        update={
            "report_id": "claims-reproducible",
            "stamp": report.stamp.model_copy(update={"reproducible_offline": True}),
        }
    )
    repo.write(RESULTS / "claims-reproducible.json", report_bytes(stamped_true).decode())
    repo.commit("results")
    [problem] = verify_results(repo.root)
    assert problem.startswith("evals/results/claims-reproducible.json: a benchmark is stamped")


def test_bench_cli_refuses_a_dirty_tree_before_running_anything(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    repo.commit("seed")
    repo.write("notes.txt", "uncommitted\n")
    assert main(["bench", "ingest", "--root", str(repo.root)]) == 2
    assert not (repo.root / "data").exists()
