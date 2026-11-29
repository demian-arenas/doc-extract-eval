"""`python -m evals run`, `verify-results`, and `pilot` end to end, offline (SPEC §6.6).

Every run happens in a throwaway repository. Transports are sentinels or
scripted empty-bodied statuses; no model output exists anywhere in these tests.
"""

from __future__ import annotations

import gzip
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from doc_extract_eval.domain.canonical import canonical_sha256
from doc_extract_eval.extraction.render import package_calls
from doc_extract_eval.llm.cassette import Cassette
from evals.cli import main
from evals.runner import lock
from evals.runner.pilot import PILOT_LOG, pilot_summary, summarize
from evals.runner.pricing import PRICING
from evals.runner.results import RESULTS, SCRATCH, verify_results
from evals.runner.run import (
    LiveProvider,
    RunSpec,
    default_cassette,
    load_split,
    reproduce,
    run_eval,
)
from evals.schemas import ArmMetrics, EvalReport
from evals.stats.protocol import n_final
from evals.synth.splits import MANIFESTS
from tests.git_support import Repo
from tests.llm_support import SECRET, Scripted, Sentinel, Sleeps

PRICES = """\
["fixture-model"]
input_per_1m = "0.10"
cached_input_per_1m = "0.025"
output_per_1m = "0.50"
source = "test fixture"
verified_on = "2026-11-28"
"""
ARMS = "llm_only,llm_only_verified"
ZERO = ["run", "--split", "dev", "--arms", ARMS, "--provider-mode", "replay"]
ZERO += ["--model", "fixture-model", "--budget-usd", "0", "--limit", "4"]
BASE_URL = "https://provider.example/v1"


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    repo = Repo(tmp_path / "repo")
    repo.copy(MANIFESTS / "dev.json")
    repo.write(PRICING, PRICES)
    repo.write(".gitignore", "evals/results/scratch/\n")
    repo.commit("seed")
    return repo


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"network call to {request.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)


def load(path: Path) -> EvalReport:
    return EvalReport.model_validate(json.loads(path.read_bytes()))


@pytest.mark.usefixtures("no_network")
def test_zero_budget_run_scores_and_writes_a_scratch_report(repo: Repo) -> None:
    assert main([*ZERO, "--scratch", "--root", str(repo.root)]) == 0
    [path] = (repo.root / SCRATCH).glob("*.json")
    report = load(path)
    assert path.stem == report.report_id
    assert RunSpec.from_report_id(report.report_id).limit == 4
    stamp = report.stamp
    assert (stamp.provider_mode, stamp.recorded_from) == ("replay", None)
    assert stamp.cost_usd == Decimal(0)
    assert (stamp.n_packages, stamp.n_llm_calls, stamp.models_returned) == (4, 0, ())
    assert set(report.metrics.arms) == {"llm_only", "llm_only_verified"}
    for block in report.metrics.arms.values():
        units = block.escalation["units_by_outcome"]
        assert isinstance(units, dict)
        assert set(units) == {"budget_exceeded"}
        overall = block.f1["overall"]
        assert isinstance(overall, dict)
        assert (overall["tp"], overall["fp"], overall["f1"]) == (0, 0, "0.000000")
        grounding = block.abstention["grounding"]
        assert isinstance(grounding, dict)
        assert (grounding["packages"], grounding["emitted"]) == (4, 0)
    assert not (repo.root / "evals/cassettes").exists()  # replay never writes a cassette


@pytest.mark.usefixtures("no_network")
def test_a_five_arm_zero_budget_run_scores_rules_and_reports_the_gate(repo: Repo) -> None:
    every = "deterministic,llm_only,llm_only_verified,hybrid,hybrid_verified"
    args = [*ZERO, "--scratch", "--root", str(repo.root)]
    args[args.index(ARMS)] = every
    assert main(args) == 0
    [path] = (repo.root / SCRATCH).glob("*.json")
    report = load(path)
    stamp = report.stamp
    assert stamp.provider_mode == "replay"
    assert (stamp.n_llm_calls, stamp.cost_usd) == (0, Decimal(0))
    assert stamp.rules_sha is not None
    assert stamp.gate_config_sha is not None
    arms = report.metrics.arms
    assert set(arms) == set(every.split(","))
    f1 = {arm: block.f1["overall"] for arm, block in arms.items()}
    deterministic = f1["deterministic"]
    assert isinstance(deterministic, dict)
    assert isinstance(deterministic["tp"], int)
    assert deterministic["tp"] > 0
    # Nothing escalated was admitted, so the hybrids keep exactly the rule output.
    assert f1["hybrid"] == f1["hybrid_verified"] == deterministic
    assert arms["deterministic"].escalation["units_by_outcome"] == {}
    for arm in ("hybrid", "hybrid_verified"):
        units = arms[arm].escalation["units_by_outcome"]
        assert isinstance(units, dict)
        assert set(units) == {"budget_exceeded"}
        assert arms[arm].gate["available"] is True
    for arm in ("deterministic", "llm_only", "llm_only_verified"):
        assert arms[arm].gate == {"available": False}


@pytest.mark.usefixtures("no_network")
def test_tracked_result_is_reproduced_and_tampering_is_caught(repo: Repo) -> None:
    assert main([*ZERO, "--root", str(repo.root)]) == 0
    [path] = (repo.root / RESULTS).glob("*.json")
    repo.commit("result")
    assert verify_results(repo.root, reproduce) == []
    assert main(["verify-results", "--root", str(repo.root)]) == 0
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace('"usd_total": "0"', '"usd_total": "1"', 1), encoding="utf-8")
    repo.commit("tamper")
    [problem] = verify_results(repo.root, reproduce)
    assert "re-running gives different metrics" in problem


def test_tracked_run_refuses_a_dirty_tree(repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    repo.write("stray.txt", "uncommitted")
    assert main([*ZERO, "--root", str(repo.root)]) == 2
    assert "git status --porcelain is non-empty" in capsys.readouterr().out
    assert not (repo.root / RESULTS).exists()


def test_report_ids_round_trip_and_reject_unknown_runs() -> None:
    spec = RunSpec("twins_dev", ("llm_only_verified", "llm_only"), "m-1.5", "none", "inline", 2)
    assert spec.arms == ("llm_only", "llm_only_verified")
    assert RunSpec.from_report_id(spec.report_id) == spec
    bad_ids = {
        "dev-fixture": "not a run report_id",
        spec.report_id.replace("b0.25", "b0.250"): "not canonical",
        "x__llm_only__m__none-omit__r0__b1": "splits",
    }
    for bad, reason in bad_ids.items():
        with pytest.raises(ValueError, match=reason):
            RunSpec.from_report_id(bad)
    with pytest.raises(ValueError, match="arms"):
        RunSpec("dev", ("oracle",), "m")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="model ID"):
        RunSpec("dev", ("llm_only",), "vendor/model")


def test_live_refuses_without_cap_endpoint_or_pricing(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    live = [*ZERO[:6], "live", *ZERO[7:], "--root", str(repo.root)]
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    assert main([*live, "--max-usd", "1"]) == 2
    assert "LLM_BASE_URL" in capsys.readouterr().out
    monkeypatch.setenv("LLM_BASE_URL", BASE_URL)
    assert main(live) == 2
    assert "--max-usd is required" in capsys.readouterr().out
    unpriced = [a if a != "fixture-model" else "unpriced-model" for a in live]
    assert main([*unpriced, "--max-usd", "1"]) == 2
    assert "provider.pricing_missing" in capsys.readouterr().out


def test_live_records_terminal_responses_and_the_report_is_replayed(repo: Repo) -> None:
    spec = RunSpec("dev", ("llm_only", "llm_only_verified"), "fixture-model", limit=2)
    cases = load_split(repo.root, "dev", 2).cases
    calls = sum(len(package_calls(case.ir, "omit")) for case in cases)
    assert calls == 6  # each of the two packages goes out as three row-capped calls
    # Two probe fallbacks (400, 400), then each package call fails three times with 503.
    transport = Scripted([400, 400, *([503] * 3 * calls)])
    live = LiveProvider(transport, BASE_URL, SECRET, sleep=Sleeps())
    report = run_eval(spec, repo.root, provider_mode="live", max_usd=Decimal(1), live=live)
    assert transport.steps == []
    path = repo.root / default_cassette(spec)
    assert len(Cassette.load(path)) == 2 + calls  # two probe exchanges and the terminal calls
    raw = gzip.decompress(path.read_bytes())
    assert SECRET.encode() not in raw
    assert b"provider.example" not in raw
    assert (report.stamp.provider_mode, report.stamp.recorded_from) == ("replay", "live")
    for block in report.metrics.arms.values():
        units = block.escalation["units_by_outcome"]
        assert isinstance(units, dict)
        assert set(units) == {"provider_error"}
    # A second live invocation replays every recorded request and sends nothing.
    again = LiveProvider(Sentinel(), BASE_URL, SECRET, sleep=Sleeps())
    rerun = run_eval(spec, repo.root, provider_mode="live", max_usd=Decimal(1), live=again)
    assert rerun.metrics == report.metrics


def test_an_interrupted_live_run_keeps_every_recorded_call(repo: Repo) -> None:
    spec = RunSpec("dev", ("llm_only",), "fixture-model", limit=2)
    cases = load_split(repo.root, "dev", 2).cases
    calls = sum(len(package_calls(case.ir, "omit")) for case in cases)
    # The probe and the first call are answered; the script then runs out, so the next
    # request raises mid-run, as an interrupt would, before `run_eval` can return.
    transport = Scripted([400, 400, 503, 503, 503])
    live = LiveProvider(transport, BASE_URL, SECRET, sleep=Sleeps())
    with pytest.raises(AssertionError, match="script ran out"):
        run_eval(spec, repo.root, provider_mode="live", max_usd=Decimal(1), live=live)
    saved = Cassette.load(repo.root / default_cassette(spec))
    assert sorted(r.attempt for r in saved) == [1, 1, 3]  # both probes and the first call
    # The saved records replay, so a re-run pays only for what is still missing.
    resumed = Scripted([*([503] * 3 * (calls - 1))])
    live = LiveProvider(resumed, BASE_URL, SECRET, sleep=Sleeps())
    run_eval(spec, repo.root, provider_mode="live", max_usd=Decimal(1), live=live)
    assert resumed.steps == []
    assert len(Cassette.load(repo.root / default_cassette(spec))) == 2 + calls


def test_live_refuses_a_cap_above_the_owner_approved_dev_cap(repo: Repo) -> None:
    spec = RunSpec("pilot", ("llm_only",), "fixture-model", limit=1)
    live = LiveProvider(Sentinel(), BASE_URL, SECRET, sleep=Sleeps())
    approved = lock.load_lock(repo.root).spend_caps_usd["dev"]
    with pytest.raises(ValueError, match="dev spend cap"):
        run_eval(spec, repo.root, provider_mode="live", max_usd=approved + 1, live=live)
    lock.save_lock(repo.root, lock.load_lock(repo.root).model_copy(update={"spend_caps_usd": {}}))
    with pytest.raises(ValueError, match="no owner-approved dev spend cap"):
        run_eval(spec, repo.root, provider_mode="live", max_usd=Decimal("0.01"), live=live)


# --- Pilot acceptance and power ---


def arm_metrics(per_package: dict[str, str], f1: str, other_share: str) -> ArmMetrics:
    return ArmMetrics(
        f1={"overall": {"f1": f1}, "per_package": dict(per_package)},
        outcome_codes={"other_wrong_value_share": other_share},
        abstention={},
        injection={},
        cost={},
        escalation={},
        gate={},
        business={},
    )


def test_pilot_accepts_a_calibrated_pilot_and_sizes_n() -> None:
    values = {f"dev-p{i:02d}": "0.850000" if i % 2 else "0.950000" for i in range(20)}
    summary = summarize(arm_metrics(values, "0.900000", "0.150000"), 20)
    assert summary.accepted
    # Deviations of ±0.05 over 20 packages: variance 0.05 / 19.
    assert abs(summary.sd_llm_pilot - Decimal("0.0512989176")) < Decimal("1e-9")
    assert summary.n_final == n_final(summary.sd_llm_pilot)
    assert summary.n_final % 4 == 0
    assert summary.n_final > 68
    assert Decimal(0) < summary.noninferiority_power < Decimal(1)


@pytest.mark.parametrize(
    ("f1", "share", "packages"),
    [
        ("0.990000", "0.100000", 20),
        ("0.700000", "0.100000", 20),
        ("0.900000", "0.250000", 20),
        ("0.900000", "0.100000", 19),
    ],
)
def test_pilot_rejects_ceiling_broken_task_vague_errors_or_a_partial_pilot(
    f1: str, share: str, packages: int
) -> None:
    values = {f"dev-p{i:02d}": "0.900000" for i in range(packages)}
    assert not summarize(arm_metrics(values, f1, share), 20).accepted


@pytest.mark.usefixtures("no_network")
def test_pilot_command_reads_a_pilot_report(repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    pilot = ["run", "--split", "pilot", "--arms", "llm_only", "--provider-mode", "replay"]
    pilot += ["--model", "fixture-model", "--budget-usd", "0", "--scratch"]
    assert main([*pilot, "--root", str(repo.root)]) == 0
    [path] = (repo.root / SCRATCH).glob("pilot__*.json")
    capsys.readouterr()
    relative = str(path.relative_to(repo.root))
    assert main(["pilot", "--report", relative, "--root", str(repo.root)]) == 1
    out = capsys.readouterr().out
    summary = json.loads(out[: out.rindex("}") + 1])
    # Zero budget: F1 0 on every package, so SD 0 and N_final 68 (ADR-003).
    assert (summary["packages"], summary["complete"], summary["f1"]) == (20, True, "0.000000")
    assert (summary["n_required"], summary["n_final"], summary["accepted"]) == (65, 68, False)
    assert "pilot: not accepted" in out
    with pytest.raises(ValueError, match="split 'pilot'"):
        pilot_summary(load(path).model_copy(update={"split": "dev"}))


@pytest.mark.usefixtures("no_network")
def test_pilot_log_records_every_evaluated_pilot(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    pilot = ["run", "--split", "pilot", "--arms", "llm_only", "--provider-mode", "replay"]
    pilot += ["--model", "fixture-model", "--budget-usd", "0", "--scratch"]
    assert main([*pilot, "--root", str(repo.root)]) == 0
    [path] = (repo.root / SCRATCH).glob("pilot__*.json")
    relative = str(path.relative_to(repo.root))
    for _ in range(2):  # a rejected pilot is logged too, each time it is evaluated
        assert main(["pilot", "--report", relative, "--log", "--root", str(repo.root)]) == 1
    capsys.readouterr()
    lines = (repo.root / PILOT_LOG).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    entry = json.loads(lines[0])
    report = load(path)
    assert entry["report_id"] == report.report_id
    assert entry["metrics_sha256"] == canonical_sha256(report.metrics)
    assert entry["stamp"]["dataset_manifest_sha"] == report.stamp.dataset_manifest_sha
    assert (entry["summary"]["accepted"], entry["summary"]["n_final"]) == (False, 68)
