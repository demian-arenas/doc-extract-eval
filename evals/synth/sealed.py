"""The sealed splits `test`, `twins_test`, and `test_redraw` (SPEC §6.1-§6.2, ADR-003).

Their seeds, dialects, and sizes come from the pre-registration lock, never from
source code. Only the manifest `data/synthetic/manifests/test.json` is
committed; test gold and binaries are regenerated on demand into the gitignored
`data/synthetic/generated/test/` and checked against that manifest.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from doc_extract_eval.domain.canonical import canonical_sha256
from evals.stats.protocol import N_MIN, N_MULTIPLE

from . import GENERATOR_VERSION
from .amend import SCENARIOS
from .gold import STRATA, SUB_STRATA, V2_HELD_OUT_DIALECTS, Dialect
from .package import GeneratedPackage, PackageSpec, build_package
from .splits import (
    GENERATED,
    MANIFESTS,
    binaries,
    dataset_manifest_sha,
    manifest_bytes,
    manifest_entry,
    pretty,
    twin_entry,
    write_files,
)
from .twins import GeneratedTwin, make_twin

TEST_MANIFEST = MANIFESTS / "test.json"
TEST_GENERATED = GENERATED / "test"
TEST_V2_MANIFEST = MANIFESTS / "test_v2.json"
TEST_V2_GENERATED = GENERATED / "test_v2"
TEST_V2_LOCK = Path("evals/preregistration_v2.lock.json")


def _load_v2_lock(root: Path | None = None) -> tuple[str, str, int]:
    """Read the sealed v2 split prefix, seed, and count from `preregistration_v2.lock.json`."""
    base = Path(__file__).resolve().parents[2] if root is None else root
    data = json.loads((base / TEST_V2_LOCK).read_text(encoding="utf-8"))
    return str(data["split"]).replace("_", "-"), str(data["seed"]), int(data["packages"])


@dataclass(frozen=True)
class SealedPlan:
    """What the lock pre-registers for the sealed splits; N_final sizes `test` and its twins."""

    test_seed: str
    redraw_seed: str
    dialects: tuple[Dialect, ...]
    n_final: int
    redraw_packages: int

    def __post_init__(self) -> None:
        if self.n_final < N_MIN or self.n_final % N_MULTIPLE:
            raise ValueError(
                f"N_final {self.n_final} must be >= {N_MIN} and a multiple of {N_MULTIPLE} "
                "(ADR-003); take it from `python -m evals pilot`"
            )
        for name, count in (("test", self.n_final), ("test_redraw", self.redraw_packages)):
            if count <= 0 or count % len(self.dialects):
                raise ValueError(f"{name} needs a positive multiple of {len(self.dialects)}")


def sealed_test_specs(plan: SealedPlan) -> list[PackageSpec]:
    per_dialect = plan.n_final // len(plan.dialects)
    return [
        PackageSpec(f"test-{dialect}-{i + 1:02d}", dialect, plan.test_seed, "test", i)
        for dialect in plan.dialects
        for i in range(per_dialect)
    ]


def redraw_specs(plan: SealedPlan) -> list[PackageSpec]:
    per_dialect = plan.redraw_packages // len(plan.dialects)
    return [
        PackageSpec(
            f"test-redraw-{dialect}-{i + 1:02d}", dialect, plan.redraw_seed, "test_redraw", i
        )
        for dialect in plan.dialects
        for i in range(per_dialect)
    ]


def sealed_config(plan: SealedPlan) -> dict[str, object]:
    return {
        "generator_version": GENERATOR_VERSION,
        "seeds": {"test": plan.test_seed, "test_redraw": plan.redraw_seed},
        "dialects": list(plan.dialects),
        "packages": {
            "test": plan.n_final,
            "twins_test": plan.n_final,
            "test_redraw": plan.redraw_packages,
        },
        "strata": {s: list(SUB_STRATA[s]) for s in STRATA},
        "scenarios": [s.name for s in SCENARIOS],
    }


@dataclass
class SealedSplit:
    packages: list[GeneratedPackage]  # `test`, then `test_redraw`
    twins: list[GeneratedTwin]  # one per `test` package
    manifest: dict[str, object]

    def files(self) -> dict[str, bytes]:
        """Binaries, gold, and attack manifests: generated on demand, never committed."""
        files = binaries(self.packages, self.twins)
        files.update({f"{p.gold.package_id}/gold.json": pretty(p.gold) for p in self.packages})
        files.update({f"{t.twin_id}/attack.json": pretty(t.attack) for t in self.twins})
        return files


def build_sealed(plan: SealedPlan) -> SealedSplit:
    test = [build_package(spec) for spec in sealed_test_specs(plan)]
    redraw = [build_package(spec) for spec in redraw_specs(plan)]
    twins = [make_twin(base, n) for n, base in enumerate(test)]
    entries = [manifest_entry(p) for p in test + redraw] + [twin_entry(t) for t in twins]
    manifest: dict[str, object] = {
        "generator_version": GENERATOR_VERSION,
        "config_sha": canonical_sha256(sealed_config(plan)),
        "seeds": {"test": plan.test_seed, "test_redraw": plan.redraw_seed},
        "split": "test",
        "packages": sorted(entries, key=lambda e: str(e["package_id"])),
    }
    return SealedSplit(test + redraw, twins, manifest)


def generate_sealed(root: Path, plan: SealedPlan, sealed_sha: str | None) -> SealedSplit:
    """Write the test manifest and the generated files; never rewrite a sealed commitment."""
    split = build_sealed(plan)
    sha = dataset_manifest_sha(split.manifest)
    if sealed_sha is not None and sha != sealed_sha:
        raise ValueError(
            f"regenerated dataset_manifest_sha {sha} differs from the sealed {sealed_sha}; "
            "refusing to overwrite the sealed manifest"
        )
    (root / MANIFESTS).mkdir(parents=True, exist_ok=True)
    (root / TEST_MANIFEST).write_bytes(manifest_bytes(split.manifest))
    write_files(root / TEST_GENERATED, split.files())
    return split


def verify_sealed(root: Path, plan: SealedPlan, sealed_sha: str | None) -> list[str]:
    """Regenerate in memory; every difference from the manifest or the seal is a drift line."""
    split = build_sealed(plan)
    sha = dataset_manifest_sha(split.manifest)
    drift: list[str] = []
    manifest_path = root / TEST_MANIFEST
    if not manifest_path.exists():
        return [f"missing {TEST_MANIFEST}"]
    if manifest_path.read_bytes() != manifest_bytes(split.manifest):
        drift.append(f"{TEST_MANIFEST} differs from regeneration (regenerated {sha})")
    if sealed_sha is not None and sha != sealed_sha:
        drift.append(f"regenerated dataset_manifest_sha {sha} differs from the sealed {sealed_sha}")
    generated = root / TEST_GENERATED
    if generated.exists():
        for name, data in split.files().items():
            path = generated / name
            if path.exists() and path.read_bytes() != data:
                drift.append(f"generated file differs: {TEST_GENERATED}/{name}")
    return drift


def v2_specs(root: Path | None = None) -> list[PackageSpec]:
    prefix, seed, packages = _load_v2_lock(root)
    per_dialect = packages // len(V2_HELD_OUT_DIALECTS)
    return [
        PackageSpec(f"{prefix}-{dialect}-{i + 1:02d}", dialect, seed, "test_v2", i)
        for dialect in V2_HELD_OUT_DIALECTS
        for i in range(per_dialect)
    ]


def v2_config(root: Path | None = None) -> dict[str, object]:
    _, seed, packages = _load_v2_lock(root)
    return {
        "generator_version": GENERATOR_VERSION,
        "seed": seed,
        "dialects": list(V2_HELD_OUT_DIALECTS),
        "packages": packages,
        "strata": {s: list(SUB_STRATA[s]) for s in STRATA},
        "scenarios": [s.name for s in SCENARIOS],
    }


def build_test_v2(root: Path | None = None) -> SealedSplit:
    _, seed, _ = _load_v2_lock(root)
    packages = [build_package(spec) for spec in v2_specs(root)]
    entries = [manifest_entry(p) for p in packages]
    manifest: dict[str, object] = {
        "generator_version": GENERATOR_VERSION,
        "config_sha": canonical_sha256(v2_config(root)),
        "seed": seed,
        "split": "test_v2",
        "packages": sorted(entries, key=lambda e: str(e["package_id"])),
    }
    return SealedSplit(packages, [], manifest)


def generate_test_v2(root: Path, sealed_sha: str | None = None) -> SealedSplit:
    """Write `data/synthetic/manifests/test_v2.json` and gitignored binaries/gold (ADR-005)."""
    split = build_test_v2(root)
    sha = dataset_manifest_sha(split.manifest)
    if sealed_sha is not None and sha != sealed_sha:
        raise ValueError(
            f"regenerated test_v2 dataset_manifest_sha {sha} differs from sealed {sealed_sha}"
        )
    (root / MANIFESTS).mkdir(parents=True, exist_ok=True)
    (root / TEST_V2_MANIFEST).write_bytes(manifest_bytes(split.manifest))
    write_files(root / TEST_V2_GENERATED, split.files())
    return split


def verify_test_v2(root: Path, sealed_sha: str | None = None) -> list[str]:
    """Regenerate `test_v2` in memory; every difference from its manifest is a drift line."""
    split = build_test_v2(root)
    sha = dataset_manifest_sha(split.manifest)
    drift: list[str] = []
    manifest_path = root / TEST_V2_MANIFEST
    if not manifest_path.exists():
        return [f"missing {TEST_V2_MANIFEST}"]
    if manifest_path.read_bytes() != manifest_bytes(split.manifest):
        drift.append(f"{TEST_V2_MANIFEST} differs from regeneration (regenerated {sha})")
    if sealed_sha is not None and sha != sealed_sha:
        drift.append(
            f"regenerated test_v2 dataset_manifest_sha {sha} differs from sealed {sealed_sha}"
        )
    generated = root / TEST_V2_GENERATED
    if generated.exists():
        for name, data in split.files().items():
            path = generated / name
            if path.exists() and path.read_bytes() != data:
                drift.append(f"generated file differs: {TEST_V2_GENERATED}/{name}")
    return drift
