"""``python -m evals synth``: generate, verify, and write on-demand synthetic inputs."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from .gold import DEV_DIALECTS, HELD_OUT_DIALECTS, Dialect
from .hostile import CASES, write_hostile
from .package import build_package
from .perf import DEFAULT_DENSE, DENSE_SIZES, write_perf
from .splits import (
    GENERATED,
    dataset_manifest_sha,
    generate_dev,
    scratch_specs,
    verify_dev,
    write_packages,
)

ALL_DIALECTS = (*DEV_DIALECTS, *HELD_OUT_DIALECTS)


def add_parser(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    synth = commands.add_parser("synth", help="synthetic corpus generator (SPEC §6.1)")
    sub = synth.add_subparsers(dest="synth_command", required=True)

    generate = sub.add_parser("generate", help="write the dev manifest, dev gold, and binaries")
    generate.add_argument("--split", choices=["dev"], required=True)
    generate.add_argument("--root", type=Path, default=Path())

    verify = sub.add_parser("verify", help="regenerate in memory and fail on any drift")
    verify.add_argument("--split", choices=["dev"], required=True)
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


def run(args: argparse.Namespace) -> int:
    command: str = args.synth_command
    if command == "generate":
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
