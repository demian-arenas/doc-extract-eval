"""The clean-tree guard, the stamp builder, and the reproduction gate (AC #17, #18)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from doc_extract_eval.domain.canonical import sha256_hex
from evals.cli import main
from evals.runner.git import git
from evals.runner.results import (
    RESULTS,
    SCRATCH,
    DirtyTreeError,
    ResultWriter,
    report_bytes,
    verify_results,
)
from evals.runner.stamp import StampError, build_stamp
from evals.schemas import EvalReport, Metrics, Stamp
from evals.scoring import SCORER_VERSION
from evals.scoring.aggregate import PackageRecord, aggregate
from evals.synth.splits import MANIFESTS, dataset_manifest_sha
from tests.git_support import ROOT, Repo
from tests.scoring_support import FIXTURE_SHA, dev_gold, predict_package, run_for

DEV_SHA = dataset_manifest_sha(json.loads((ROOT / MANIFESTS / "dev.json").read_bytes()))
CREATED = datetime(2026, 11, 28, tzinfo=UTC)


def records(arm: str = "llm_only") -> list[PackageRecord]:
    return [
        PackageRecord(
            g,
            run_for(
                g, predict_package(g), arm=arm, usd=Decimal("0.0100"), latency_ms=5 * n, calls=n
            ),
        )
        for n, g in enumerate(dev_gold()[:2], start=1)
    ]


def rerun(report: EvalReport, root: Path) -> Metrics:
    """The fixture's offline reproducer: rescore the same inputs."""
    return aggregate({"llm_only": records()})


def fixture_report(
    root: Path, report_id: str = "dev-fixture", writer: ResultWriter | None = None
) -> EvalReport:
    data = records()
    stamp = build_stamp(
        root=root,
        runs=[r.run for r in data],
        golds=[r.gold for r in data],
        dataset_manifest_sha=DEV_SHA,
        sealed_test_manifest_sha="TBD",
        created_at=CREATED,
        own_writes=writer.written if writer else (),
    )
    metrics = aggregate({"llm_only": data})
    return EvalReport(report_id=report_id, stamp=stamp, split="dev", metrics=metrics, contrasts=())


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    repo = Repo(tmp_path)
    repo.commit("seed")
    return repo


def test_writer_refuses_a_dirty_tree_and_scratch_still_writes(repo: Repo) -> None:
    report = fixture_report(repo.root)
    repo.write("notes.txt", "uncommitted\n")
    with pytest.raises(DirtyTreeError, match="git status --porcelain is non-empty"):
        ResultWriter(repo.root)
    path = ResultWriter(repo.root, scratch=True).write(report)
    assert path == repo.root / SCRATCH / "dev-fixture.json"
    assert not (repo.root / RESULTS / "dev-fixture.json").exists()
    (repo.root / "notes.txt").unlink()
    (repo.root / "uv.lock").write_text("modified\n", encoding="utf-8")
    with pytest.raises(DirtyTreeError):
        ResultWriter(repo.root)


def test_writer_requires_a_stamp_from_the_clean_head(repo: Repo) -> None:
    stale = fixture_report(repo.root)
    repo.commit("move HEAD")
    with pytest.raises(DirtyTreeError, match="git_commit="):
        ResultWriter(repo.root).write(stale)
    repo.write("notes.txt", "uncommitted\n")
    dirty = fixture_report(repo.root)
    assert dirty.stamp.git_dirty is True
    (repo.root / "notes.txt").unlink()
    with pytest.raises(DirtyTreeError, match="git_dirty=false"):
        ResultWriter(repo.root).write(dirty)


def test_writer_tolerates_only_its_own_writes(repo: Repo) -> None:
    writer = ResultWriter(repo.root)
    writer.append_jsonl(RESULTS / "log.jsonl", {"n": 1})
    writer.write(fixture_report(repo.root, "first", writer))
    second = fixture_report(repo.root, "second", writer)
    assert second.stamp.git_dirty is False  # the writer's own files do not dirty the stamp
    writer.write(second)
    repo.write("intruder.txt", "x\n")
    with pytest.raises(DirtyTreeError, match=r"intruder\.txt"):
        writer.write(fixture_report(repo.root, "third", writer))
    assert sorted(p.name for p in (repo.root / RESULTS).iterdir()) == [
        "first.json",
        "log.jsonl",
        "second.json",
    ]


def test_stamp_builder_fills_every_field(repo: Repo) -> None:
    stamp = fixture_report(repo.root).stamp
    assert stamp.model_fields_set == set(Stamp.model_fields)
    golds = dev_gold()[:2]
    assert stamp.git_commit == git(repo.root, "rev-parse", "HEAD").stdout.strip()
    assert stamp.git_dirty is False
    assert stamp.dataset_manifest_sha == DEV_SHA
    assert stamp.sealed_test_manifest_sha == "TBD"
    assert (stamp.prompt_sha, stamp.schema_sha, stamp.pricing_sha) == (FIXTURE_SHA,) * 3
    assert (stamp.rules_sha, stamp.gate_config_sha) == (None, None)  # llm_only has no rules
    assert stamp.scorer_version == SCORER_VERSION
    assert stamp.provider_mode == "replay"
    assert stamp.model_requested == "fixture-model"
    assert stamp.cost_usd == Decimal("0.0200")
    assert stamp.n_packages == 2
    assert stamp.n_gold_items == sum(len(g.items) for g in golds)
    assert stamp.n_negatives == sum(len(g.negatives) for g in golds)
    assert stamp.n_llm_calls == 3
    assert (stamp.latency_ms.p50, stamp.latency_ms.p95, stamp.latency_ms.max) == (5, 10, 10)
    assert (stamp.bootstrap.B, stamp.bootstrap.seed) == (2000, 20261127)
    assert stamp.uv_lock_sha == sha256_hex((repo.root / "uv.lock").read_bytes())
    assert stamp.python.startswith("3.12")
    assert stamp.platform
    assert stamp.reproducible_offline is True
    assert stamp.created_at == CREATED


def test_stamp_takes_the_least_reproducible_mode_and_rejects_mixed_hashes(repo: Repo) -> None:
    mixed = records("deterministic") + records("hybrid")
    stamp = build_stamp(
        root=repo.root,
        runs=[r.run for r in mixed],
        golds=[r.gold for r in mixed],
        dataset_manifest_sha=DEV_SHA,
        sealed_test_manifest_sha="TBD",
    )
    assert stamp.provider_mode == "replay"
    assert stamp.rules_sha == FIXTURE_SHA
    assert stamp.n_packages == 2
    run = records()[0].run
    other = run.model_copy(
        update={"config": run.config.model_copy(update={"model_requested": "other-model"})}
    )
    with pytest.raises(StampError, match="model_requested"):
        build_stamp(
            root=repo.root,
            runs=[run, other],
            golds=[],
            dataset_manifest_sha=DEV_SHA,
            sealed_test_manifest_sha="TBD",
        )


def test_stamp_cost_counts_a_verified_pair_once(repo: Repo) -> None:
    def cost(data: list[PackageRecord]) -> Decimal:
        return build_stamp(
            root=repo.root,
            runs=[r.run for r in data],
            golds=[r.gold for r in data],
            dataset_manifest_sha=DEV_SHA,
            sealed_test_manifest_sha="TBD",
        ).cost_usd

    # Two packages at $0.01 each; the verified twin replays the same calls.
    assert cost(records("llm_only")) == Decimal("0.02")
    assert cost(records("llm_only") + records("llm_only_verified")) == Decimal("0.02")
    assert cost(records("llm_only_verified")) == Decimal("0.02")
    assert cost(records("llm_only") + records("hybrid_verified")) == Decimal("0.04")


def test_stamp_llm_calls_count_a_verified_pair_once(repo: Repo) -> None:
    def calls(data: list[PackageRecord]) -> int:
        return build_stamp(
            root=repo.root,
            runs=[r.run for r in data],
            golds=[r.gold for r in data],
            dataset_manifest_sha=DEV_SHA,
            sealed_test_manifest_sha="TBD",
        ).n_llm_calls

    single = calls(records("llm_only"))
    assert single > 0
    assert calls(records("llm_only") + records("llm_only_verified")) == single
    assert calls(records("llm_only_verified")) == single
    assert calls(records("llm_only") + records("hybrid_verified")) == single + calls(
        records("hybrid_verified")
    )


def with_prompt(record: PackageRecord, prompt_sha: str) -> PackageRecord:
    run = record.run
    config = run.config.model_copy(update={"prompt_sha": prompt_sha})
    return PackageRecord(record.gold, run.model_copy(update={"config": config}))


def test_stamp_hashes_a_per_arm_prompt_lineup_and_rejects_disagreement_within_an_arm(
    repo: Repo,
) -> None:
    def stamp(data: list[PackageRecord]) -> Stamp:
        return build_stamp(
            root=repo.root,
            runs=[r.run for r in data],
            golds=[r.gold for r in data],
            dataset_manifest_sha=DEV_SHA,
            sealed_test_manifest_sha="TBD",
        )

    rows = [with_prompt(r, "a" * 64) for r in records("llm_only")]
    hybrid = [with_prompt(r, "b" * 64) for r in records("hybrid")]
    assert stamp(rows).prompt_sha == "a" * 64  # one arm: its own prompt
    lineup = stamp(rows + hybrid).prompt_sha
    assert lineup not in {"a" * 64, "b" * 64}
    assert stamp(hybrid + rows).prompt_sha == lineup  # order-free
    with pytest.raises(StampError, match="arm 'llm_only' disagree on prompt_sha"):
        stamp([rows[0], with_prompt(records()[1], "c" * 64)])


def commit_result(repo: Repo, edit: Callable[[str], str] | None = None) -> Path:
    path = ResultWriter(repo.root).write(fixture_report(repo.root))
    if edit is not None:
        path.write_text(edit(path.read_text(encoding="utf-8")), encoding="utf-8")
    repo.commit("add result")
    return path


def test_verify_results_passes_vacuously_and_ignores_untracked_files(repo: Repo) -> None:
    assert verify_results(repo.root, rerun) == []
    repo.write(RESULTS / "untracked.json", "{}")
    assert verify_results(repo.root, rerun) == []
    assert main(["verify-results", "--root", str(repo.root)]) == 0


def test_verify_results_reproduces_metrics_byte_for_byte(repo: Repo) -> None:
    commit_result(repo)
    assert verify_results(repo.root, rerun) == []
    tampered = Repo(repo.root.parent / "tampered")
    tampered.commit("seed")
    commit_result(tampered, lambda text: text.replace('"f1": "1.000000"', '"f1": "0.990000"', 1))
    [problem] = verify_results(tampered.root, rerun)
    assert "re-running gives different metrics" in problem


def test_verify_results_without_an_offline_reproducer_fails_loudly(repo: Repo) -> None:
    commit_result(repo)
    [problem] = verify_results(repo.root)
    assert "cannot re-run offline" in problem
    assert main(["verify-results", "--root", str(repo.root)]) == 1


def test_verify_results_requires_a_clean_stamp_and_an_ancestor_commit(repo: Repo) -> None:
    base = repo.commit("base")
    git(repo.root, "switch", "--quiet", "-c", "side")
    side = repo.commit("side only")
    git(repo.root, "switch", "--quiet", "main")
    report = fixture_report(repo.root)

    def committed(name: str, **stamp: object) -> None:
        changed = report.model_copy(
            update={"report_id": name, "stamp": report.stamp.model_copy(update=stamp)}
        )
        repo.write(RESULTS / f"{name}.json", report_bytes(changed).decode())

    committed("dirty", git_dirty=True)
    committed("side", git_commit=side)
    committed("unknown", git_commit="f" * 40)
    committed("fine", git_commit=base)
    repo.write(RESULTS / "invalid.json", json.dumps({"report_id": "invalid"}))
    repo.commit("results")
    problems = verify_results(repo.root, rerun)
    assert len(problems) == 4
    assert any(p.startswith("evals/results/dirty.json: stamped git_dirty=true") for p in problems)
    assert any(f"{side} is not an ancestor of HEAD" in p for p in problems)
    assert any(f"{'f' * 40} is unknown" in p for p in problems)
    assert any(p.startswith("evals/results/invalid.json: does not validate") for p in problems)
