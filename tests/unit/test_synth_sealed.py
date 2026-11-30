"""The sealed splits: generated from the lock's plan, manifest-only commit (SPEC §6.1-§6.2).

These tests never build the real sealed split: they swap the lock's sealed seeds
for unit seeds, so no test reads held-out test content.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from evals.runner import lock
from evals.synth.cli import main
from evals.synth.gold import HELD_OUT_DIALECTS
from evals.synth.sealed import (
    TEST_GENERATED,
    TEST_MANIFEST,
    SealedPlan,
    build_sealed,
    generate_sealed,
    verify_sealed,
)
from evals.synth.splits import GOLD, dataset_manifest_sha, manifest_bytes
from tests.git_support import ROOT

SEEDS = {"test": "unit-sealed-v1", "twins_test": "unit-sealed-v1", "test_redraw": "unit-redraw-v1"}
PLAN = SealedPlan("unit-sealed-v1", "unit-redraw-v1", HELD_OUT_DIALECTS, 40, 20)


@pytest.fixture(scope="module")
def manifest() -> dict[str, object]:
    return build_sealed(PLAN).manifest


def unit_root(root: Path) -> Path:
    """A root whose unsealed lock carries unit seeds in place of the sealed ones."""
    committed = lock.load_lock(ROOT)
    plans = {
        name: plan.model_copy(
            update={
                "seed": SEEDS[name],
                "packages": plan.packages if name == "test_redraw" else None,
            }
        )
        for name, plan in committed.sealed_splits.items()
    }
    unit = committed.model_copy(
        update={
            "sealed_splits": plans,
            "sealed_test_manifest_sha": "TBD",
            "frozen": None,
            "amendments": (),
        }
    )
    (root / lock.LOCK).parent.mkdir(parents=True, exist_ok=True)
    lock.save_lock(root, unit)
    return root


def test_plan_sizes_follow_n_final_balanced_over_the_held_out_dialects(
    manifest: dict[str, object],
) -> None:
    entries = manifest["packages"]
    assert isinstance(entries, list)
    assert Counter(e["split"] for e in entries) == {"test": 40, "twins_test": 40, "test_redraw": 20}
    for split, per_dialect in (("test", 10), ("twins_test", 10), ("test_redraw", 5)):
        dialects = Counter(e["dialect"] for e in entries if e["split"] == split)
        assert dialects == dict.fromkeys(HELD_OUT_DIALECTS, per_dialect)
    twins = {e["package_id"]: e["base_package_id"] for e in entries if e["split"] == "twins_test"}
    assert sorted(twins.values()) == sorted(
        e["package_id"] for e in entries if e["split"] == "test"
    )
    assert [e["package_id"] for e in entries] == sorted(e["package_id"] for e in entries)
    assert manifest["seeds"] == {"test": PLAN.test_seed, "test_redraw": PLAN.redraw_seed}


def test_regeneration_is_deterministic_and_seed_dependent(manifest: dict[str, object]) -> None:
    assert manifest_bytes(build_sealed(PLAN).manifest) == manifest_bytes(manifest)
    other = SealedPlan("unit-sealed-v2", PLAN.redraw_seed, HELD_OUT_DIALECTS, 40, 20)
    assert dataset_manifest_sha(build_sealed(other).manifest) != dataset_manifest_sha(manifest)


@pytest.mark.parametrize(("n_final", "redraw"), [(36, 20), (42, 20), (40, 18)])
def test_plan_refuses_sizes_adr_003_forbids(n_final: int, redraw: int) -> None:
    with pytest.raises(ValueError, match="multiple of 4"):
        SealedPlan(PLAN.test_seed, PLAN.redraw_seed, HELD_OUT_DIALECTS, n_final, redraw)


def test_generate_commits_only_the_manifest_and_verify_reports_drift(tmp_path: Path) -> None:
    split = generate_sealed(tmp_path, PLAN, None)
    sha = dataset_manifest_sha(split.manifest)
    assert not (tmp_path / GOLD).exists()
    assert (tmp_path / TEST_GENERATED / "test-E-01" / "gold.json").is_file()
    assert (tmp_path / TEST_GENERATED / "test-E-01-twin" / "attack.json").is_file()
    assert verify_sealed(tmp_path, PLAN, sha) == []

    [mismatch] = verify_sealed(tmp_path, PLAN, "0" * 64)
    assert "differs from the sealed" in mismatch
    with pytest.raises(ValueError, match="refusing to overwrite"):
        generate_sealed(tmp_path, PLAN, "0" * 64)
    gold = tmp_path / TEST_GENERATED / "test-F-02" / "gold.json"
    gold.write_bytes(gold.read_bytes() + b" ")
    manifest = tmp_path / TEST_MANIFEST
    manifest.write_bytes(manifest.read_bytes().replace(b'"test"', b'"dev"', 1))
    drift = "\n".join(verify_sealed(tmp_path, PLAN, sha))
    assert "manifests/test.json differs from regeneration" in drift
    assert "generated file differs: data/synthetic/generated/test/test-F-02/gold.json" in drift


def test_cli_takes_n_final_until_sealed_then_reads_it_from_the_lock(tmp_path: Path) -> None:
    root = ["--root", str(unit_root(tmp_path))]
    assert main(["synth", "generate", "--split", "test", *root]) == 2  # no --n-final yet
    assert main(["synth", "generate", "--split", "test", "--n-final", "42", *root]) == 2
    assert main(["synth", "verify", "--split", "test", *root]) == 1  # not sealed yet
    assert main(["synth", "generate", "--split", "test", "--n-final", "40", *root]) == 0
    sha = dataset_manifest_sha(json.loads((tmp_path / TEST_MANIFEST).read_bytes()))

    # `seal` records the hash and N_final; from then on the lock is the only source.
    sealed = lock.load_lock(tmp_path)
    plans = {
        name: plan.model_copy(update={"packages": plan.packages or 40})
        for name, plan in sealed.sealed_splits.items()
    }
    lock.save_lock(
        tmp_path,
        sealed.model_copy(update={"sealed_test_manifest_sha": sha, "sealed_splits": plans}),
    )
    assert main(["synth", "verify", "--split", "test", *root]) == 0
    assert main(["synth", "generate", "--split", "test", *root]) == 0
    assert main(["synth", "generate", "--split", "test", "--n-final", "44", *root]) == 2
