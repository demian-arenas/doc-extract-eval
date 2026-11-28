"""The dev split, its committed manifest and gold, and drift verification (SPEC §6.1-§6.2)."""

from __future__ import annotations

import dataclasses
import json
import shutil
from collections import Counter
from pathlib import Path

from evals.synth.cli import main
from evals.synth.package import GeneratedPackage, Slot, build_package
from evals.synth.splits import (
    GOLD,
    MANIFESTS,
    DevSplit,
    dataset_manifest_sha,
    dev_specs,
    manifest_bytes,
    scratch_specs,
    verify_dev,
)

REPO = Path(__file__).resolve().parents[2]
ENTRY_KEYS = {
    "package_id",
    "split",
    "dialect",
    "stratum_counts",
    "package_semantic_sha",
    "gold_sha",
    "byte_sha_advisory",
}


def test_dev_has_twelve_packages_per_dev_dialect_on_seed_dev_v1(dev_split: DevSplit) -> None:
    golds = [p.gold for p in dev_split.packages]
    assert len({g.package_id for g in golds}) == 48
    assert Counter(g.dialect for g in golds) == {"A": 12, "B": 12, "C": 12, "D": 12}
    assert {(g.seed, g.split) for g in golds} == {("dev-v1", "dev")}


def test_pilot_is_five_per_dialect_and_every_pilot_package_has_a_twin(dev_split: DevSplit) -> None:
    subsets = dev_split.manifest["subsets"]
    assert isinstance(subsets, dict)
    pilot = subsets["pilot"]
    assert Counter(package_id.split("-")[1] for package_id in pilot) == dict.fromkeys("ABCD", 5)
    assert set(pilot) <= {p.gold.package_id for p in dev_split.packages}
    assert sorted(t.base.gold.package_id for t in dev_split.twins) == sorted(pilot)


def test_regeneration_reproduces_the_committed_manifest_and_gold(dev_split: DevSplit) -> None:
    assert (REPO / MANIFESTS / "dev.json").read_bytes() == manifest_bytes(dev_split.manifest)
    gold_root = REPO / GOLD
    committed = {
        path.relative_to(gold_root).as_posix(): path.read_bytes()
        for path in (gold_root / "dev").rglob("*.json")
    }
    assert committed == dev_split.gold_files()


def test_manifest_entries_carry_the_spec_fields_sorted_by_package_id() -> None:
    manifest = json.loads((REPO / MANIFESTS / "dev.json").read_text())
    entries = manifest["packages"]
    assert [e["package_id"] for e in entries] == sorted(e["package_id"] for e in entries)
    assert all(set(entry) >= ENTRY_KEYS for entry in entries)
    assert Counter(e["split"] for e in entries) == {"dev": 48, "twins_dev": 20}
    assert {"generator_version", "config_sha", "seed"} <= set(manifest)


def test_dataset_sha_ignores_only_the_advisory_byte_hashes() -> None:
    manifest = json.loads((REPO / MANIFESTS / "dev.json").read_text())
    sha = dataset_manifest_sha(manifest)
    entries = manifest["packages"]
    advisory = {
        **manifest,
        "packages": [{**entries[0], "byte_sha_advisory": "0" * 64}, *entries[1:]],
    }
    assert dataset_manifest_sha(advisory) == sha
    content = {**manifest, "packages": [{**entries[0], "gold_sha": "0" * 64}, *entries[1:]]}
    assert dataset_manifest_sha(content) != sha


def test_verify_reports_every_kind_of_drift(tmp_path: Path) -> None:
    shutil.copytree(REPO / MANIFESTS, tmp_path / MANIFESTS)
    shutil.copytree(REPO / GOLD, tmp_path / GOLD)
    assert verify_dev(tmp_path) == []

    gold = tmp_path / GOLD / "dev"
    edited = gold / "dev-A-01.json"
    edited.write_text(edited.read_text().replace('"clean"', '"dialect_headers"', 1))
    (gold / "dev-B-02.json").unlink()
    (gold / "dev-Z-99.json").write_text("{}\n")
    manifest = tmp_path / MANIFESTS / "dev.json"
    manifest.write_bytes(manifest.read_bytes().replace(b'"dev-v1"', b'"dev-v2"', 1))

    drift = "\n".join(verify_dev(tmp_path))
    assert "manifests/dev.json differs" in drift
    assert "gold drift in data/synthetic/gold/dev/dev-A-01.json" in drift
    assert "missing gold file data/synthetic/gold/dev/dev-B-02.json" in drift
    assert "unexpected gold file data/synthetic/gold/dev/dev-Z-99.json" in drift


def test_cli_generates_then_verifies_and_fails_on_drift(tmp_path: Path) -> None:
    root = ["--root", str(tmp_path)]
    assert main(["synth", "generate", "--split", "dev", *root]) == 0
    assert main(["synth", "verify", "--split", "dev", *root]) == 0
    assert (tmp_path / "data/synthetic/generated/dev/dev-A-01/quote.xlsx").is_file()
    (tmp_path / MANIFESTS / "dev.json").write_text("{}\n")
    assert main(["synth", "verify", "--split", "dev", *root]) == 1


def _drawn_content(package: GeneratedPackage) -> dict[str, dict[str, object]]:
    fields = {
        "source_description", "stratum", "sub_stratum", "sku", "description", "quantity", "uom",
        "unit_price", "extended_price", "currency", "lead_time_days", "null_reasons",
    }  # fmt: skip
    return {
        item.source_sku or item.item_id: item.model_dump(include=fields)
        for item in package.gold.items
    }


def test_packages_depend_only_on_their_own_spec() -> None:
    specs = dev_specs()[::7]
    forward = [build_package(spec).gold for spec in specs]
    for spec in scratch_specs("order-v1", ["E", "G"], 1):  # unrelated work in between
        build_package(spec)
    backward = [build_package(spec).gold for spec in reversed(specs)]
    assert forward == backward[::-1]


def test_adding_a_stratum_slot_never_perturbs_existing_items() -> None:
    for spec in dev_specs()[::12]:
        before = _drawn_content(build_package(spec))
        extra = (Slot("added/0", "ambiguous_measure", "m_meters"), Slot("added/1", "clean", None))
        after = _drawn_content(build_package(dataclasses.replace(spec, extra_slots=extra)))
        assert len(after) == len(before) + 2
        assert {key: after[key] for key in before} == before
