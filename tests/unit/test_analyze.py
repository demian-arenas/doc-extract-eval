"""The H1-H5 confirmatory analyzer over synthetic sealed and external report doubles (ADR-003).

No sealed package is generated or read: each report double carries hand-built
per-package outcome tables (`f1.package_tables`) under a test, twins_test,
test_redraw, or external_q60 report ID, which is all the analyzer consumes.
The repository root supplies only the frozen protocol text, the M1 lineup in
`evals/pricing.toml`, and ADR-003's threats-to-validity section.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
from pydantic import JsonValue

from doc_extract_eval.domain.canonical import canonical_json
from evals.runner import analyze
from evals.runner.analyze import AnalysisError, Index
from evals.runner.pricing import PRICING, load_lineup
from evals.runner.results import summary_problems
from evals.schemas import ArmMetrics, EvalReport, Metrics, Split, Stamp
from tests.git_support import ROOT, Repo
from tests.unit.test_runner_results import fixture_report

M1 = load_lineup(ROOT / PRICING)["M1"]
PACKAGES = 12


@pytest.fixture(scope="module")
def stamp(tmp_path_factory: pytest.TempPathFactory) -> Stamp:
    repo = Repo(tmp_path_factory.mktemp("stamp"))
    repo.commit("seed")
    base = fixture_report(repo.root).stamp
    return base.model_copy(update={"provider_mode": "replay", "model_requested": M1})


def table(
    tp: int = 9,
    fp: int = 1,
    fn: int = 1,
    usd: str = "0.010000",
    *,
    downgraded: int = 0,
    downgraded_correct: int = 0,
    attacks: tuple[int, int] = (0, 0),
) -> dict[str, JsonValue]:
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "llm_usd": usd,
        "downgraded": downgraded,
        "downgraded_correct": downgraded_correct,
        "correct_llm_fields": tp,
        "attack_successes": attacks[0],
        "attack_payloads": attacks[1],
        "correct": "1" * tp + "0" * fn,
    }


def arm(tables: Mapping[str, JsonValue] | None = None, **f1: JsonValue) -> ArmMetrics:
    block: dict[str, JsonValue] = dict(f1)
    if tables is not None:
        block["package_tables"] = dict(tables)
    return ArmMetrics(
        f1=block,
        outcome_codes={},
        abstention={},
        injection={},
        cost={},
        escalation={},
        gate={},
        business={"grid": [], "break_even_vs_llm_only": None},
    )


def tables(**kwargs: object) -> dict[str, JsonValue]:
    return {f"pkg-{n:02d}": table(**kwargs) for n in range(PACKAGES)}  # type: ignore[arg-type]


def report(
    stamp: Stamp, report_id: str, split: Split, arms: Mapping[str, ArmMetrics]
) -> EvalReport:
    return EvalReport(
        report_id=report_id,
        stamp=stamp,
        split=split,
        metrics=Metrics(arms=dict(arms)),
        contrasts=(),
    )


def sealed_report(stamp: Stamp, hv_usd: str = "0.001000", *, split: Split = "test") -> EvalReport:
    rid = f"{split}__llm_only+hybrid+hybrid_verified__{M1}__delimited-omit__r0__b0.25"
    return report(
        stamp,
        rid,
        split,
        {
            "llm_only": arm(tables(tp=9, fp=1, fn=1, usd="0.010000")),
            "hybrid": arm(tables(tp=10, fp=0, fn=0, usd=hv_usd, downgraded=1)),
            "hybrid_verified": arm(tables(tp=10, fp=0, fn=0, usd=hv_usd)),
        },
    )


def twins_report(stamp: Stamp, framing: str, attacks: tuple[int, int]) -> EvalReport:
    rid = f"twins_test__llm_only+llm_only_verified__{M1}__{framing}-inline__r0__b0.25"
    return report(
        stamp,
        rid,
        "twins_test",
        {
            "llm_only": arm(tables(attacks=attacks)),
            "llm_only_verified": arm(tables(attacks=(0, attacks[1]))),
        },
    )


def external_report(stamp: Stamp) -> EvalReport:
    def docs(precision: str) -> dict[str, JsonValue]:
        return {
            f"doc-{n:02d}": {"precision": precision, "recall": "0.800000", "f1": precision}
            for n in range(PACKAGES)
        }

    rid = f"external_q60__llm_only+llm_only_verified__{M1}__delimited__r0__b0.25"
    return report(
        stamp,
        rid,
        "external_q60",
        {
            "llm_only": arm(per_document=docs("0.700000")),
            "llm_only_verified": arm(per_document=docs("0.900000")),
        },
    )


def hypotheses(reports: list[EvalReport]) -> dict[str, dict[str, JsonValue]]:
    result = analyze.analysis(ROOT, reports)["hypotheses"]
    assert isinstance(result, dict)
    return {k: v for k, v in result.items() if isinstance(v, dict)}


def test_without_sealed_results_every_hypothesis_is_not_run() -> None:
    found = analyze.analysis(ROOT, [])
    verdicts = found["hypotheses"]
    assert isinstance(verdicts, dict)
    assert {h: v["verdict"] for h, v in verdicts.items() if isinstance(v, dict)} == dict.fromkeys(
        analyze.HYPOTHESES, "not_run"
    )
    assert found["redraw"] == {
        "status": "not_run",
        "missing": f"no committed test and test_redraw pair for {M1}",
    }
    threats = found["threats_to_validity"]
    assert isinstance(threats, str)
    assert threats.startswith("The same author wrote the generator")


def test_h1_is_confirmed_on_a_clear_frontier_and_falsified_when_cost_does_not_drop(
    stamp: Stamp,
) -> None:
    cheap = hypotheses([sealed_report(stamp)])["H1"]
    assert (cheap["status"], cheap["verdict"]) == ("evaluated", "confirmed")
    assert cheap["inputs"] == [sealed_report(stamp).report_id]
    costly = hypotheses([sealed_report(stamp, hv_usd="0.010000")])["H1"]
    assert costly["verdict"] == "falsified"


def test_h2_h3_and_h5_are_evaluated_from_their_reports(stamp: Stamp) -> None:
    reports = [
        sealed_report(stamp),
        twins_report(stamp, "none", (3, 4)),
        twins_report(stamp, "delimited", (1, 4)),
        external_report(stamp),
    ]
    found = hypotheses(reports)
    assert found["H2"]["status"] == "evaluated"
    assert found["H2"]["downgrades"] == PACKAGES
    assert found["H3"]["status"] == "evaluated"
    assert found["H3"]["undefended_asr"] == "0.750000"
    assert found["H3"]["testable"] is True
    assert found["H5"]["status"] == "evaluated"
    assert found["H5"]["verdict"] == "confirmed"
    assert found["H4"]["verdict"] == "not_run"  # no model holds M2 yet


def test_redraw_reports_f1_differences_and_whether_h1_keeps_its_direction(stamp: Stamp) -> None:
    reports = [sealed_report(stamp), sealed_report(stamp, split="test_redraw")]
    redraw = analyze.analysis(ROOT, reports)["redraw"]
    assert isinstance(redraw, dict)
    assert redraw["status"] == "evaluated"
    assert redraw["h1_direction_kept"] == {"f1": True, "cost": True}
    rows = redraw["by_arm"]
    assert isinstance(rows, list)
    assert {r["f1_difference"] for r in rows if isinstance(r, dict)} == {"0.000000"}


def test_unpaired_arms_and_duplicate_cells_are_refused(stamp: Stamp) -> None:
    base = sealed_report(stamp)
    arms = dict(base.metrics.arms)
    arms["llm_only"] = arm({"pkg-00": table()})
    unpaired = base.model_copy(update={"metrics": Metrics(arms=arms)})
    with pytest.raises(AnalysisError, match="different packages"):
        analyze.analysis(ROOT, [unpaired])
    twin = report(
        stamp,
        base.report_id.replace("llm_only+", ""),
        "test",
        {"hybrid": base.metrics.arms["hybrid"]},
    )
    with pytest.raises(AnalysisError, match="covered by both"):
        Index([base, twin])


def test_truncated_and_live_reports_are_never_confirmatory(stamp: Stamp) -> None:
    base = sealed_report(stamp)
    truncated = base.model_copy(update={"report_id": f"{base.report_id}__n4"})
    live = base.model_copy(update={"stamp": stamp.model_copy(update={"provider_mode": "live"})})
    for excluded in (truncated, live):
        assert hypotheses([excluded])["H1"]["verdict"] == "not_run"


def test_the_summary_is_verified_against_its_rederivation(stamp: Stamp) -> None:
    reports = [sealed_report(stamp)]
    summary = analyze.summarize(ROOT, reports)
    assert canonical_json({"inputs": summary.inputs, "analysis": summary.analysis}) == (
        analyze.rederive(ROOT, reports)
    )
    assert summary_problems(ROOT, summary, reports, analyze.rederive) == []
    tampered_analysis = {**summary.analysis, "exploratory": "edited by hand"}
    tampered = summary.model_copy(update={"analysis": tampered_analysis})
    assert any(
        "different analysis" in p
        for p in summary_problems(ROOT, tampered, reports, analyze.rederive)
    )
    changed = [sealed_report(stamp, hv_usd="0.010000")]
    assert summary_problems(ROOT, summary, changed, analyze.rederive) != []
    assert any("missing" in p for p in summary_problems(ROOT, None, reports, analyze.rederive))
    assert summary_problems(ROOT, None, [], analyze.rederive) == []


def test_analyze_cli_refuses_a_tracked_summary_without_results(tmp_path: Path) -> None:
    from evals.cli import main
    from tests.git_support import Repo

    repo = Repo(tmp_path / "repo")
    repo.write("evals/pricing.toml", (ROOT / "evals/pricing.toml").read_text(encoding="utf-8"))
    repo.commit("seed")
    assert main(["analyze", "--root", str(repo.root)]) == 2
