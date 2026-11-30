"""The pre-registration lock: seal, freeze, amend, sealed-run gate, and ordering (AC #19)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from evals.cli import main
from evals.runner import lock
from evals.runner.git import git
from evals.runner.lock import LockError, SealedRunHashes, SealedRunRefused
from evals.runner.results import ResultWriter
from evals.scoring import SCORER_VERSION
from evals.synth.splits import dataset_manifest_sha
from tests.git_support import ROOT, Repo

NOW = datetime(2026, 11, 28, tzinfo=UTC)
SHA = {name: f"{n:064x}" for n, name in enumerate(("rules", "gate", "prompt", "schema"), start=1)}
N_FINAL = 68


def entries(split: str, count: int) -> list[dict[str, object]]:
    return [
        {
            "package_id": f"{split}-{i:03d}",
            "split": split,
            "package_semantic_sha": "a" * 64,
            "byte_sha_advisory": "b" * 64,
        }
        for i in range(count)
    ]


MANIFEST: dict[str, object] = {
    "split": "test",
    "seeds": {"test": "unit-v1", "test_redraw": "unit-redraw-v1"},
    "packages": entries("test", N_FINAL)
    + entries("test_redraw", 20)
    + entries("twins_test", N_FINAL),
}
SCANNER = "src/doc_extract_eval/ingestion/scanner.py"
RULES = "src/doc_extract_eval/extraction/deterministic/rules.py"


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    repo = Repo(tmp_path / "repo")
    repo.write(lock.TEST_MANIFEST, json.dumps(MANIFEST))
    repo.commit("pre-registration")
    return repo


def frozen_lock(root: Path) -> lock.PreregistrationLock:
    lock.seal(root)
    return lock.freeze(
        lock.load_lock(root),
        rules_sha=SHA["rules"],
        gate_config_sha=SHA["gate"],
        prompt_sha=SHA["prompt"],
        schema_sha=SHA["schema"],
        n_final=68,
        now=NOW,
    )


def test_the_committed_lock_is_valid_and_pins_the_code_constants() -> None:
    committed = lock.load_lock(ROOT)
    assert committed.sealed
    n_final = committed.sealed_splits["test"].packages
    assert n_final is not None
    assert n_final >= 68
    assert n_final % 4 == 0
    assert committed.sealed_splits["twins_test"].packages == n_final
    assert committed.frozen is not None
    assert committed.frozen.n_final == n_final
    assert [h.id for h in committed.hypotheses] == ["H1", "H2", "H3", "H4", "H5"]
    assert committed.protocol == lock.expected_protocol()
    assert committed.protocol.confirmatory_family == ("H1", "H2a", "H3a", "H4a", "H5")
    assert (committed.protocol.bootstrap.B, committed.protocol.bootstrap.seed) == (2000, 20261127)
    assert committed.protocol.power.n_required_at_zero_pilot_sd == 65
    assert committed.protocol.power.n_final_at_zero_pilot_sd == 68
    assert committed.sealed_splits["test_redraw"].packages == 20
    assert lock.lock_bytes(committed) == (ROOT / lock.LOCK).read_bytes()


def test_seal_writes_the_hash_once_into_the_lock_and_adr(repo: Repo) -> None:
    sha = lock.seal(repo.root)
    assert sha == dataset_manifest_sha(MANIFEST)
    sealed = lock.load_lock(repo.root)
    assert sealed.sealed_test_manifest_sha == sha
    assert {name: plan.packages for name, plan in sealed.sealed_splits.items()} == {
        "test": N_FINAL,
        "twins_test": N_FINAL,
        "test_redraw": 20,
    }
    assert f"sealed_test_manifest_sha: {sha}" in (repo.root / lock.ADR).read_text(encoding="utf-8")
    repo.commit("seal")
    assert lock.check(repo.root) == []
    with pytest.raises(LockError, match="already"):
        lock.seal(repo.root)
    assert main(["seal", "--root", str(repo.root)]) == 2


def test_seal_refuses_without_a_manifest_or_once_code_exists(repo: Repo) -> None:
    (repo.root / lock.TEST_MANIFEST).unlink()
    with pytest.raises(LockError, match="missing"):
        lock.seal(repo.root)
    repo.write(lock.TEST_MANIFEST, json.dumps(MANIFEST))
    repo.write(SCANNER, "")
    with pytest.raises(LockError, match="scanner or rule code exists"):
        lock.seal(repo.root)
    assert lock.load_lock(repo.root).sealed_test_manifest_sha == "TBD"


@pytest.mark.parametrize(
    ("counts", "match"),
    [
        ({"test": 66, "twins_test": 66, "test_redraw": 20}, "multiple of 4"),
        ({"test": 36, "twins_test": 36, "test_redraw": 20}, ">= 40"),
        ({"test": 68, "twins_test": 64, "test_redraw": 20}, "the plan"),
        ({"test": 68, "twins_test": 68, "test_redraw": 16}, "the plan"),
    ],
)
def test_seal_refuses_a_manifest_that_does_not_fit_the_plan(
    repo: Repo, counts: dict[str, int], match: str
) -> None:
    packages = [e for split, n in counts.items() for e in entries(split, n)]
    repo.write(lock.TEST_MANIFEST, json.dumps({**MANIFEST, "packages": packages}))
    with pytest.raises(LockError, match=match):
        lock.seal(repo.root)
    assert lock.load_lock(repo.root).sealed_test_manifest_sha == "TBD"


def test_freeze_refuses_an_n_final_other_than_the_sealed_one(repo: Repo) -> None:
    lock.seal(repo.root)
    with pytest.raises(LockError, match="72 differs from the 68 sealed test packages"):
        lock.freeze(
            lock.load_lock(repo.root),
            rules_sha=SHA["rules"],
            gate_config_sha=SHA["gate"],
            prompt_sha=SHA["prompt"],
            schema_sha=SHA["schema"],
            n_final=72,
        )


def test_check_flags_a_plan_that_differs_from_the_sealed_manifest(repo: Repo) -> None:
    lock.seal(repo.root)
    repo.commit("seal")
    sealed = lock.load_lock(repo.root)
    plans = {
        name: plan.model_copy(update={"packages": 72}) if name == "test" else plan
        for name, plan in sealed.sealed_splits.items()
    }
    lock.save_lock(repo.root, sealed.model_copy(update={"sealed_splits": plans}))
    [problem] = lock.check(repo.root)
    assert "sealed_splits packages" in problem


def test_freeze_needs_a_seal_and_amend_needs_a_reason(repo: Repo) -> None:
    with pytest.raises(LockError, match="unsealed"):
        lock.freeze(
            lock.load_lock(repo.root),
            rules_sha=SHA["rules"],
            gate_config_sha=SHA["gate"],
            prompt_sha=SHA["prompt"],
            schema_sha=SHA["schema"],
            n_final=68,
        )
    frozen = frozen_lock(repo.root)
    assert frozen.frozen is not None
    assert frozen.frozen.scorer_version == SCORER_VERSION
    with pytest.raises(LockError, match="already frozen"):
        lock.freeze(
            frozen,
            rules_sha=SHA["rules"],
            gate_config_sha=SHA["gate"],
            prompt_sha=SHA["prompt"],
            schema_sha=SHA["schema"],
            n_final=68,
        )
    with pytest.raises(LockError, match="reason"):
        lock.amend(frozen, field="n_final", value="72", reason="  ")
    with pytest.raises(ValidationError, match="multiple of 4"):
        lock.amend(frozen, field="n_final", value="70", reason="pilot re-run")
    amended = lock.amend(frozen, field="n_final", value="72", reason="pilot re-run", now=NOW)
    assert amended.frozen is not None
    assert amended.frozen.n_final == 72
    [entry] = amended.amendments
    assert (entry.field, entry.old, entry.new, entry.reason) == (
        "n_final",
        "68",
        "72",
        "pilot re-run",
    )
    lock.save_lock(repo.root, amended)
    assert lock.load_lock(repo.root) == amended


def sealed_repo(repo: Repo) -> lock.PreregistrationLock:
    frozen = frozen_lock(repo.root)
    lock.save_lock(repo.root, frozen)
    repo.commit("seal and freeze")
    return frozen


def matching(**changes: str) -> SealedRunHashes:
    values = {
        "dataset_manifest_sha": dataset_manifest_sha(MANIFEST),
        "rules_sha": SHA["rules"],
        "gate_config_sha": SHA["gate"],
        "prompt_sha": SHA["prompt"],
        "schema_sha": SHA["schema"],
        "scorer_version": SCORER_VERSION,
    }
    return SealedRunHashes(**{**values, **changes})


@pytest.mark.parametrize(
    "change",
    [
        {"dataset_manifest_sha": "c" * 64},
        {"rules_sha": "c" * 64},
        {"gate_config_sha": "c" * 64},
        {"prompt_sha": "c" * 64},
        {"schema_sha": "c" * 64},
        {"scorer_version": "9.9.9"},
    ],
)
def test_a_sealed_run_refuses_on_any_hash_mismatch(repo: Repo, change: dict[str, str]) -> None:
    frozen = sealed_repo(repo)
    with pytest.raises(SealedRunRefused, match=next(iter(change))):
        lock.authorize_sealed_run(
            frozen,
            split="test",
            hashes=matching(**change),
            reason="first look",
            writer=ResultWriter(repo.root),
        )
    assert not (repo.root / lock.ACCESS_LOG).exists()


def test_a_matching_sealed_run_appends_to_the_access_log(repo: Repo) -> None:
    frozen = sealed_repo(repo)
    writer = ResultWriter(repo.root)
    for split in ("test", "twins_test"):
        lock.authorize_sealed_run(
            frozen, split=split, hashes=matching(), reason="first look", writer=writer, now=NOW
        )
    lines = (repo.root / lock.ACCESS_LOG).read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["split"] for line in lines] == ["test", "twins_test"]
    assert json.loads(lines[0])["git_commit"] == git(repo.root, "rev-parse", "HEAD").stdout.strip()
    for refused in (
        {"lock": lock.load_lock(ROOT), "writer": writer},  # sealed but unfrozen
        {"lock": frozen, "writer": ResultWriter(repo.root, scratch=True)},
    ):
        with pytest.raises(SealedRunRefused):
            lock.authorize_sealed_run(
                refused["lock"],  # type: ignore[arg-type]
                split="test",
                hashes=matching(),
                reason="again",
                writer=refused["writer"],  # type: ignore[arg-type]
            )
    assert len((repo.root / lock.ACCESS_LOG).read_text(encoding="utf-8").splitlines()) == 2


def hand_seal(root: Path) -> None:
    """Seal by editing the lock directly, bypassing `seal`'s own refusal."""
    sealed = lock.load_lock(root).model_copy(
        update={"sealed_test_manifest_sha": dataset_manifest_sha(MANIFEST)}
    )
    lock.save_lock(root, sealed)


def test_code_committed_before_the_seal_fails_the_lock_check(repo: Repo) -> None:
    repo.write(SCANNER, "")
    early = repo.commit("scanner first")
    problems = lock.check(repo.root)
    assert any(f"commit {early} adds files" in p and "before any seal" in p for p in problems)
    assert any("ingestion/ exists but the lock is not sealed" in p for p in problems)
    hand_seal(repo.root)
    seal = repo.commit("seal afterwards")
    problems = lock.check(repo.root)
    assert any(f"does not come after the seal commit {seal}" in p for p in problems)
    assert main(["lock", "check", "--root", str(repo.root)]) == 1


def test_code_in_the_seal_commit_itself_fails(repo: Repo) -> None:
    lock.seal(repo.root)
    repo.write(RULES, "")
    same = repo.commit("seal and rules together")
    problems = lock.check(repo.root)
    assert any(f"commit {same} adds files" in p and f"seal commit {same}" in p for p in problems)


def test_code_committed_after_the_seal_passes(repo: Repo) -> None:
    lock.seal(repo.root)
    repo.commit("seal")
    repo.write(SCANNER, "")
    repo.write(RULES, "")
    repo.commit("scanner and rules")
    assert lock.check(repo.root) == []
    assert main(["lock", "check", "--root", str(repo.root)]) == 0


def test_uncommitted_code_fails_while_the_lock_is_unsealed(repo: Repo) -> None:
    repo.write(RULES, "")
    [problem] = lock.check(repo.root)
    assert "extraction/deterministic/ exists but the lock is not sealed" in problem


def test_a_shallow_clone_fails_with_a_fix_hint(repo: Repo, tmp_path: Path) -> None:
    repo.commit("second")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "--quiet", "--depth", "1", f"file://{repo.root}", str(clone))
    [problem] = lock.check(clone)
    assert "fetch-depth: 0" in problem


def test_protocol_and_adr_drift_fail_the_check(repo: Repo) -> None:
    path = repo.root / lock.LOCK
    data = json.loads(path.read_bytes())
    data["protocol"]["alpha"] = "0.1"
    path.write_text(json.dumps(data), encoding="utf-8")
    adr = repo.root / lock.ADR
    adr.write_text(adr.read_text(encoding="utf-8").replace("sealed_test_manifest_sha: TBD", ""))
    problems = lock.check(repo.root)
    assert len(problems) == 2
    assert "protocol constants differ" in problems[0]
    assert "commitment line" in problems[1]
    path.write_text("{}", encoding="utf-8")
    [invalid] = lock.check(repo.root)
    assert "invalid" in invalid
