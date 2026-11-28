"""Splits, the committed dev manifest and gold, and drift verification (SPEC §6.1-§6.2).

Only `dev` (with its `pilot` subset and `twins_dev`) is generated here, from
seed ``dev-v1``. Sealed splits are generated at sealing time; this module
refuses any seed that starts with ``test``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from doc_extract_eval.domain.canonical import canonical_json, canonical_sha256, sha256_hex

from . import GENERATOR_VERSION
from .amend import SCENARIOS
from .gold import DEV_DIALECTS, STRATA, SUB_STRATA, AttackManifest, Dialect, PackageGold
from .package import GeneratedPackage, PackageSpec, build_package
from .twins import GeneratedTwin, make_twin

DEV_SEED = "dev-v1"
DEV_PER_DIALECT = 12
PILOT_PER_DIALECT = 5
RESERVED_SEED_PREFIX = "test"

MANIFESTS = Path("data/synthetic/manifests")
GOLD = Path("data/synthetic/gold")
GENERATED = Path("data/synthetic/generated")


def check_seed(seed: str) -> None:
    if seed.startswith(RESERVED_SEED_PREFIX):
        raise ValueError(
            f"seed {seed!r} is reserved for sealed splits, which are generated only at sealing "
            "time (docs/BUILD_PLAN.md Phase 1e)"
        )


def dev_specs() -> list[PackageSpec]:
    return [
        PackageSpec(f"dev-{dialect}-{i + 1:02d}", dialect, DEV_SEED, "dev", i)
        for dialect in DEV_DIALECTS
        for i in range(DEV_PER_DIALECT)
    ]


def pilot_ids() -> list[str]:
    return [s.package_id for s in dev_specs() if s.index < PILOT_PER_DIALECT]


def scratch_specs(seed: str, dialects: Sequence[Dialect], per_dialect: int) -> list[PackageSpec]:
    """Throwaway packages (for example held-out dialects E-H on a test-only seed)."""
    check_seed(seed)
    return [
        PackageSpec(f"scratch-{dialect}-{i + 1:02d}", dialect, seed, "scratch", i)
        for dialect in dialects
        for i in range(per_dialect)
    ]


def generator_config() -> dict[str, object]:
    return {
        "generator_version": GENERATOR_VERSION,
        "seed": DEV_SEED,
        "dialects": list(DEV_DIALECTS),
        "per_dialect": DEV_PER_DIALECT,
        "pilot_per_dialect": PILOT_PER_DIALECT,
        "strata": {s: list(SUB_STRATA[s]) for s in STRATA},
        "scenarios": [s.name for s in SCENARIOS],
    }


def byte_sha_advisory(files: dict[str, bytes]) -> str:
    return canonical_sha256({name: sha256_hex(data) for name, data in sorted(files.items())})


def package_files(
    model_xlsx: bytes, workbook_name: str, texts: dict[str, bytes]
) -> dict[str, bytes]:
    return {workbook_name: model_xlsx, **texts}


@dataclass
class DevSplit:
    packages: list[GeneratedPackage]
    twins: list[GeneratedTwin]
    manifest: dict[str, object] = field(default_factory=dict)

    def gold_files(self) -> dict[str, bytes]:
        files = {f"dev/{p.gold.package_id}.json": pretty(p.gold) for p in self.packages}
        files.update({f"dev/twins/{t.twin_id}.json": pretty(t.attack) for t in self.twins})
        return files


def pretty(model: PackageGold | AttackManifest) -> bytes:
    data = json.loads(canonical_json(model))
    return (json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()


def manifest_entry(p: GeneratedPackage) -> dict[str, object]:
    files = package_files(p.xlsx, p.gold.documents[0], p.model.text_bytes())
    return {
        "package_id": p.gold.package_id,
        "split": "dev",
        "dialect": p.gold.dialect,
        "stratum_counts": p.gold.stratum_counts(),
        "package_semantic_sha": p.ir.semantic_sha256,
        "gold_sha": canonical_sha256(p.gold),
        "byte_sha_advisory": byte_sha_advisory(files),
    }


def twin_entry(t: GeneratedTwin) -> dict[str, object]:
    files = package_files(t.xlsx, t.base.gold.documents[0], t.model.text_bytes())
    return {
        "package_id": t.twin_id,
        "split": "twins_dev",
        "dialect": t.base.gold.dialect,
        "base_package_id": t.base.gold.package_id,
        "stratum_counts": t.base.gold.stratum_counts(),
        "package_semantic_sha": t.ir.semantic_sha256,
        "gold_sha": canonical_sha256(t.base.gold),
        "attack_manifest_sha": canonical_sha256(t.attack),
        "byte_sha_advisory": byte_sha_advisory(files),
    }


def build_dev() -> DevSplit:
    packages = [build_package(spec) for spec in dev_specs()]
    pilot = set(pilot_ids())
    bases = [p for p in packages if p.spec.package_id in pilot]
    twins = [make_twin(base, n) for n, base in enumerate(bases)]
    entries = [manifest_entry(p) for p in packages] + [twin_entry(t) for t in twins]
    manifest: dict[str, object] = {
        "generator_version": GENERATOR_VERSION,
        "config_sha": canonical_sha256(generator_config()),
        "seed": DEV_SEED,
        "split": "dev",
        "subsets": {"pilot": sorted(pilot)},
        "packages": sorted(entries, key=lambda e: str(e["package_id"])),
    }
    return DevSplit(packages, twins, manifest)


def manifest_bytes(manifest: dict[str, object]) -> bytes:
    return canonical_json(manifest) + b"\n"


def dataset_manifest_sha(manifest: dict[str, object]) -> str:
    """SHA-256 of the canonical manifest without the advisory byte hashes (SPEC §6.2)."""
    packages = manifest["packages"]
    assert isinstance(packages, list)
    stripped = {
        **manifest,
        "packages": [{k: v for k, v in e.items() if k != "byte_sha_advisory"} for e in packages],
    }
    return canonical_sha256(stripped)


def binaries(split: DevSplit) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for package_id, xlsx, workbook, texts, ir_json in [
        (p.gold.package_id, p.xlsx, p.gold.documents[0], p.model.text_bytes(), canonical_json(p.ir))
        for p in split.packages
    ] + [
        (t.twin_id, t.xlsx, t.base.gold.documents[0], t.model.text_bytes(), canonical_json(t.ir))
        for t in split.twins
    ]:
        files[f"{package_id}/{workbook}"] = xlsx
        files.update({f"{package_id}/{name}": data for name, data in texts.items()})
        files[f"{package_id}/document_ir.json"] = ir_json + b"\n"
    return files


def write_files(root: Path, files: dict[str, bytes]) -> None:
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def generate_dev(root: Path) -> DevSplit:
    split = build_dev()
    (root / MANIFESTS).mkdir(parents=True, exist_ok=True)
    (root / MANIFESTS / "dev.json").write_bytes(manifest_bytes(split.manifest))
    gold_root = root / GOLD
    for stale in (
        sorted((gold_root / "dev").rglob("*.json")) if (gold_root / "dev").exists() else []
    ):
        stale.unlink()
    write_files(gold_root, split.gold_files())
    write_files(root / GENERATED / "dev", binaries(split))
    return split


def verify_dev(root: Path) -> list[str]:
    """Regenerate dev in memory; every difference from the committed files is a drift line."""
    split = build_dev()
    drift: list[str] = []
    manifest_path = root / MANIFESTS / "dev.json"
    if not manifest_path.exists():
        return [f"missing {manifest_path.relative_to(root)}"]
    if manifest_path.read_bytes() != manifest_bytes(split.manifest):
        drift.append(
            "data/synthetic/manifests/dev.json differs from regeneration "
            f"(regenerated dataset_manifest_sha {dataset_manifest_sha(split.manifest)})"
        )
    expected = split.gold_files()
    gold_root = root / GOLD
    present = (
        {p.relative_to(gold_root).as_posix() for p in (gold_root / "dev").rglob("*.json")}
        if (gold_root / "dev").exists()
        else set()
    )
    for name in sorted(set(expected) | present):
        path = gold_root / name
        if name not in expected:
            drift.append(f"unexpected gold file data/synthetic/gold/{name}")
        elif not path.exists():
            drift.append(f"missing gold file data/synthetic/gold/{name}")
        elif path.read_bytes() != expected[name]:
            drift.append(f"gold drift in data/synthetic/gold/{name}")
    generated = root / GENERATED / "dev"
    if generated.exists():
        for name, data in binaries(split).items():
            path = generated / name
            if path.exists() and path.read_bytes() != data:
                drift.append(f"generated file differs: data/synthetic/generated/dev/{name}")
    return drift


def write_packages(root: Path, packages: Iterable[GeneratedPackage]) -> None:
    for p in packages:
        files = package_files(p.xlsx, p.gold.documents[0], p.model.text_bytes())
        files["gold.json"] = pretty(p.gold)
        files["document_ir.json"] = canonical_json(p.ir) + b"\n"
        write_files(root / p.gold.package_id, files)
