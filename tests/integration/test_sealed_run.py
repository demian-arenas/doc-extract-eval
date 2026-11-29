"""Sealed evaluation runs against the frozen lock, offline (SPEC §6.6, ADR-003).

Blindness: the real sealed splits are never generated here. Each test seals a
throwaway repository to a *unit* plan (its own seeds) and swaps that plan in for
the lock's through `evals.runner.run.sealed_plan`, so every sealed package a
test touches is a synthetic double. Runs use zero budget, so no model output
exists anywhere in these tests.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from evals.cli import main
from evals.runner import analyze, lock, run
from evals.runner.pricing import PRICING
from evals.runner.results import RESULTS, SCRATCH, verify_results
from evals.runner.run import (
    LiveProvider,
    RunSpec,
    code_hashes,
    default_cassette,
    load_split,
    reproduce,
    run_eval,
)
from evals.synth.gold import HELD_OUT_DIALECTS
from evals.synth.sealed import SealedPlan, build_sealed
from evals.synth.splits import dataset_manifest_sha, manifest_bytes
from tests.git_support import Repo
from tests.integration.test_eval_run import PRICES
from tests.llm_support import Sentinel

PLAN = SealedPlan("unit-sealed-v1", "unit-redraw-v1", HELD_OUT_DIALECTS, 40, 20)
FROZEN_AT = datetime(2026, 11, 28, tzinfo=UTC)
ARMS = "llm_only,llm_only_verified"
SEALED = ["run", "--split", "test", "--arms", ARMS, "--provider-mode", "replay"]
SEALED += ["--model", "fixture-model", "--budget-usd", "0", "--limit", "4"]
LOG = lock.ACCESS_LOG


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    monkeypatch.setattr(run, "sealed_plan", lambda root: PLAN)
    repo = Repo(tmp_path / "repo")
    repo.write(lock.TEST_MANIFEST, manifest_bytes(build_sealed(PLAN).manifest).decode())
    repo.write(PRICING, PRICES)
    repo.write(".gitignore", "evals/results/scratch/\n")
    lock.seal(repo.root)
    repo.commit("seal the unit plan")
    return repo


def sealed_sha(repo: Repo) -> str:
    return lock.load_lock(repo.root).sealed_test_manifest_sha


def freeze(repo: Repo, **changes: object) -> None:
    hashes = code_hashes(sealed_sha(repo))
    values = {
        "rules_sha": hashes.rules_sha,
        "gate_config_sha": hashes.gate_config_sha,
        "prompt_sha": hashes.prompt_sha,
        "schema_sha": hashes.schema_sha,
        "n_final": PLAN.n_final,
    }
    frozen = lock.freeze(lock.load_lock(repo.root), now=FROZEN_AT, **values)  # type: ignore[arg-type]
    if changes:
        assert frozen.frozen is not None
        frozen = frozen.model_copy(update={"frozen": frozen.frozen.model_copy(update=changes)})
    lock.save_lock(repo.root, frozen)
    repo.commit("freeze")


def log_entries(repo: Repo) -> list[dict[str, object]]:
    path = repo.root / LOG
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"network call to {request.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)


def test_the_unit_plan_is_a_double_not_the_lock_plan(repo: Repo) -> None:
    committed = lock.load_lock(repo.root).sealed_splits
    assert PLAN.test_seed != committed["test"].seed
    assert PLAN.redraw_seed != committed["test_redraw"].seed
    assert sealed_sha(repo) == dataset_manifest_sha(build_sealed(PLAN).manifest)


@pytest.mark.usefixtures("no_network")
def test_an_unfrozen_lock_refuses_every_sealed_split(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    for split in ("test", "twins_test", "test_redraw"):
        args = [*SEALED, "--scratch", "--root", str(repo.root)]
        args[args.index("test")] = split
        assert main(args) == 2
        assert "the lock is not frozen" in capsys.readouterr().out
    assert log_entries(repo) == []


@pytest.mark.usefixtures("no_network")
def test_a_frozen_run_is_logged_once_and_verify_results_never_appends(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    freeze(repo)
    assert main([*SEALED, "--scratch", "--root", str(repo.root)]) == 0
    assert log_entries(repo) == []  # a scratch run is checked but never logged
    reason = "first confirmatory pass"
    assert main([*SEALED, "--reason", reason, "--root", str(repo.root)]) == 0
    [entry] = log_entries(repo)
    spec = RunSpec.from_report_id(str(entry["report_id"]))
    assert (spec.split, spec.limit, spec.model) == ("test", 4, "fixture-model")
    assert entry["reason"] == reason
    assert entry["provider_mode"] == "replay"
    assert entry["dataset_manifest_sha"] == sealed_sha(repo)
    assert entry["arms"] == ["llm_only", "llm_only_verified"]
    report = json.loads((repo.root / RESULTS / f"{spec.report_id}.json").read_bytes())
    tables = report["metrics"]["arms"]["llm_only"]["f1"]["package_tables"]
    assert len(tables) == 4
    repo.commit("sealed result")
    capsys.readouterr()
    assert main(["verify-results", "--root", str(repo.root)]) == 1
    assert "confirmatory-summary.json is missing" in capsys.readouterr().out
    assert main(["analyze", "--root", str(repo.root)]) == 0
    repo.commit("summary")
    assert verify_results(repo.root, reproduce, analyze.rederive) == []
    assert main(["verify-results", "--root", str(repo.root)]) == 0
    assert len(log_entries(repo)) == 1


@pytest.mark.usefixtures("no_network")
@pytest.mark.parametrize(
    ("changes", "named"),
    [
        ({"rules_sha": "0" * 64}, "rules_sha"),
        ({"prompt_sha": "0" * 64}, "prompt_sha"),
        ({"n_final": 44}, "n_final"),
    ],
)
def test_a_hash_or_n_final_mismatch_refuses_the_run(
    repo: Repo, capsys: pytest.CaptureFixture[str], changes: dict[str, object], named: str
) -> None:
    freeze(repo, **changes)
    assert main([*SEALED, "--root", str(repo.root)]) == 2
    out = capsys.readouterr().out
    assert f"{named}: lock" in out
    assert "lock amend --reason" in out
    assert log_entries(repo) == []


def test_a_reproduction_accepts_the_pre_amendment_value_and_a_new_run_does_not(
    repo: Repo,
) -> None:
    freeze(repo)
    prereg = lock.load_lock(repo.root)
    amended = lock.amend(
        prereg, field="rules_sha", value="1" * 64, reason="rule fix", now=FROZEN_AT
    )
    hashes = code_hashes(sealed_sha(repo))
    with pytest.raises(lock.SealedRunRefused, match="rules_sha"):
        lock.check_sealed_run(amended, split="test", hashes=hashes)
    lock.check_sealed_run(amended, split="test", hashes=hashes, allow_amended=True)


def test_the_repeats_subset_is_three_packages_per_dialect_and_shares_the_test_cassette(
    repo: Repo,
) -> None:
    loaded = load_split(repo.root, "test", subset="repeats")
    assert loaded.split_packages == PLAN.n_final
    ids = [c.package_id for c in loaded.cases]
    assert len(ids) == 12
    for dialect in HELD_OUT_DIALECTS:
        chosen = [c.package_id for c in loaded.cases if c.gold.dialect == dialect]
        assert (
            chosen
            == sorted(
                c.package_id
                for c in load_split(repo.root, "test").cases
                if c.gold.dialect == dialect
            )[:3]
        )
    spec = RunSpec("test", ("llm_only",), "fixture-model", repeat=2, subset="repeats")
    assert spec.report_id.endswith("__r2__b0.25__repeats")
    assert RunSpec.from_report_id(spec.report_id) == spec
    assert default_cassette(spec) == default_cassette(
        RunSpec("test", ("llm_only",), "fixture-model")
    )
    with pytest.raises(ValueError, match="subset"):
        RunSpec("dev", ("llm_only",), "fixture-model", subset="repeats")


def test_a_live_sealed_run_needs_an_owner_approved_cap_before_any_call(repo: Repo) -> None:
    freeze(repo)
    spec = RunSpec("test", ("llm_only",), "fixture-model", limit=1)
    live = LiveProvider(Sentinel(), "https://provider.example/v1", None)
    with pytest.raises(ValueError, match="sealed spend cap"):
        run_eval(spec, repo.root, provider_mode="live", max_usd=Decimal("0.01"), live=live)
    assert (
        main(["lock", "set-cap", "--scope", "sealed", "--usd", "5", "--root", str(repo.root)]) == 0
    )
    assert lock.load_lock(repo.root).spend_caps_usd["sealed"] == Decimal(5)
    capped = lock.load_lock(repo.root)
    with pytest.raises(ValueError, match="exceeds the owner-approved sealed spend cap"):
        lock.check_spend_cap(capped, "sealed", Decimal("5.01"))
    lock.check_spend_cap(capped, "sealed", Decimal(5))
    assert log_entries(repo) == []


def test_lock_hashes_prints_the_values_lock_freeze_records(
    capsys: pytest.CaptureFixture[str], repo: Repo
) -> None:
    assert main(["lock", "hashes", "--root", str(repo.root)]) == 0
    out = capsys.readouterr().out
    hashes = code_hashes(sealed_sha(repo))
    for value in (hashes.rules_sha, hashes.gate_config_sha, hashes.prompt_sha, hashes.schema_sha):
        assert value in out
    assert (repo.root / SCRATCH).exists() is False
