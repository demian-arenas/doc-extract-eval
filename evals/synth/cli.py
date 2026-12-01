"""``python -m evals synth``: generate, verify, and write on-demand synthetic inputs."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from evals.runner import lock

from .gold import DEV_DIALECTS, HELD_OUT_DIALECTS, V2_HELD_OUT_DIALECTS, Dialect
from .hostile import CASES, write_hostile
from .package import build_package
from .perf import DEFAULT_DENSE, DENSE_SIZES, write_perf
from .sealed import (
    TEST_GENERATED,
    TEST_V2_GENERATED,
    SealedPlan,
    generate_sealed,
    generate_test_v2,
    verify_sealed,
    verify_test_v2,
)
from .splits import (
    GENERATED,
    dataset_manifest_sha,
    generate_dev,
    scratch_specs,
    verify_dev,
    write_packages,
)

ALL_DIALECTS = (*DEV_DIALECTS, *HELD_OUT_DIALECTS, *V2_HELD_OUT_DIALECTS)


def add_parser(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    synth = commands.add_parser("synth", help="synthetic corpus generator (SPEC §6.1)")
    sub = synth.add_subparsers(dest="synth_command", required=True)

    generate = sub.add_parser(
        "generate", help="write a split's manifest, plus its gold and binaries (test: gitignored)"
    )
    generate.add_argument("--split", choices=["dev", "test", "test_v2"], required=True)
    generate.add_argument(
        "--n-final",
        type=int,
        help="test only: N_final from `python -m evals pilot`; read from the lock once sealed",
    )
    generate.add_argument("--root", type=Path, default=Path())

    verify = sub.add_parser("verify", help="regenerate in memory and fail on any drift")
    verify.add_argument("--split", choices=["dev", "test", "test_v2"], required=True)
    verify.add_argument("--root", type=Path, default=Path())

    scratch = sub.add_parser("scratch", help="throwaway packages on a non-reserved seed")
    scratch.add_argument("--seed", required=True)
    scratch.add_argument("--dialects", default="".join(HELD_OUT_DIALECTS))
    scratch.add_argument("--per-dialect", type=int, default=2)
    scratch.add_argument("--out", type=Path, default=GENERATED / "scratch")

    hostile = sub.add_parser("hostile", help="hostile inputs labelled with expected errors")
    hostile.add_argument("--out", type=Path, default=GENERATED / "hostile")
    hostile.add_argument("--case", action="append", default=[], choices=[c.name for c in CASES])

    perf = sub.add_parser("perf", help="padded packages and value-dense sheets")
    perf.add_argument("--out", type=Path, default=GENERATED / "perf")
    perf.add_argument(
        "--dense", action="append", choices=list(DENSE_SIZES), help="default: 100k and 1m"
    )


def sealed_plan(root: Path, n_final: int | None) -> tuple[SealedPlan, str | None]:
    """The lock's sealed split plan, and its sealed hash once the lock is sealed."""
    prereg = lock.load_lock(root)
    plans = prereg.sealed_splits
    if any(plan.dialects != HELD_OUT_DIALECTS for plan in plans.values()):
        raise ValueError(f"the lock's sealed splits must use the dialects {HELD_OUT_DIALECTS}")
    if prereg.sealed:
        sealed_n = plans["test"].packages
        if n_final is not None and n_final != sealed_n:
            raise ValueError(f"--n-final {n_final} differs from the sealed N_final {sealed_n}")
        n_final = sealed_n
    if n_final is None:
        raise ValueError("pass --n-final <N_final from `python -m evals pilot`>")
    redraw = plans["test_redraw"]
    assert redraw.packages is not None  # pre-registered from the start
    plan = SealedPlan(plans["test"].seed, redraw.seed, HELD_OUT_DIALECTS, n_final, redraw.packages)
    return plan, prereg.sealed_test_manifest_sha if prereg.sealed else None


def _generate_test(root: Path, n_final: int | None) -> int:
    plan, sealed_sha = sealed_plan(root, n_final)
    split = generate_sealed(root, plan, sealed_sha)
    print(
        f"synth: wrote the test manifest ({plan.n_final} test, {len(split.twins)} twins_test, "
        f"{plan.redraw_packages} test_redraw packages; gold and binaries gitignored under "
        f"{TEST_GENERATED}); dataset_manifest_sha {dataset_manifest_sha(split.manifest)}"
    )
    return 0


def _verify_test(root: Path) -> int:
    if not lock.load_lock(root).sealed:
        print("synth verify: the lock is not sealed; run `python -m evals seal` first")
        return 1
    plan, sealed_sha = sealed_plan(root, None)
    drift = verify_sealed(root, plan, sealed_sha)
    for line in drift:
        print(line)
    if drift:
        print("Fix: the sealed manifest is never rewritten; revert the generator or input change.")
        return 1
    print(f"synth verify: the test manifest reproduces sealed_test_manifest_sha {sealed_sha}")
    return 0


def run(args: argparse.Namespace) -> int:
    command: str = args.synth_command
    if command == "generate" and args.split == "test":
        return _generate_test(args.root, args.n_final)
    if command == "verify" and args.split == "test":
        return _verify_test(args.root)
    if command == "generate" and args.split == "test_v2":
        v2_split = generate_test_v2(args.root)
        print(
            f"synth: wrote the test_v2 manifest ({len(v2_split.packages)} packages, dialects "
            f"{''.join(V2_HELD_OUT_DIALECTS)}; gold and binaries gitignored under "
            f"{TEST_V2_GENERATED}); dataset_manifest_sha {dataset_manifest_sha(v2_split.manifest)}"
        )
        return 0
    if command == "verify" and args.split == "test_v2":
        drift = verify_test_v2(args.root)
        for line in drift:
            print(line)
        if drift:
            print("Fix: the test_v2 manifest is sealed; revert the generator or input change.")
            return 1
        print("synth verify: test_v2 manifest reproduces regeneration")
        return 0
    if command == "generate":
        if args.n_final is not None:
            raise ValueError("--n-final applies to --split test only")
        split = generate_dev(args.root)
        print(
            f"synth: wrote {len(split.packages)} dev packages and {len(split.twins)} twins; "
            f"dataset_manifest_sha {dataset_manifest_sha(split.manifest)}"
        )
        return 0
    if command == "verify":
        drift = verify_dev(args.root)
        for line in drift:
            print(line)
        if drift:
            print("Fix: run `make data` and commit the manifest and gold, or revert the change.")
            return 1
        print("synth verify: dev manifest and gold match regeneration")
        return 0
    if command == "scratch":
        dialects = list(args.dialects.upper())
        bad = [d for d in dialects if d not in ALL_DIALECTS]
        if bad:
            raise ValueError(f"unknown dialects {bad}; choose from {''.join(ALL_DIALECTS)}")
        specs = scratch_specs(args.seed, cast(list[Dialect], dialects), args.per_dialect)
        write_packages(args.out, (build_package(spec) for spec in specs))
        print(f"synth: wrote {len(specs)} scratch packages to {args.out}")
        return 0
    if command == "hostile":
        labels = write_hostile(args.out, args.case)
        print(f"synth: wrote {len(labels)} hostile cases to {args.out}")
        return 0
    if command == "perf":
        labels = write_perf(args.out, args.dense or DEFAULT_DENSE)
        print(f"synth: wrote {len(labels)} perf cases to {args.out}")
        return 0
    raise AssertionError(command)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals")
    add_parser(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(argv)
    try:
        return run(args)
    except ValueError as error:
        print(f"synth: {error}")
        return 2
