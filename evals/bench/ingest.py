"""``python -m evals bench ingest``: the stamped ingestion benchmark (SPEC §6.8).

Every trial is a fresh ``python -I`` subprocess running `worker.py`. For each
(implementation, case) one discarded warm-up runs first; then the measured
trials, 7 per padding case and 5 per dense case, run in one order shuffled
with seed 0, so drift in machine state spreads across implementations and
scales. Every trial must succeed and report the same cell count as the other
trials of its (implementation, case), or the benchmark aborts.

The scanner runs with raised limits (`BENCH_LIMITS`, recorded in the report):
the 100x padded styles part compresses beyond the default 200:1 ratio cap,
and the 10M-cell sheet exceeds the default cell, size, and inflated-byte caps.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import platform
import pyexpat
import random
import subprocess
import sys
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path

from doc_extract_eval.domain.canonical import canonical_sha256, sha256_hex
from doc_extract_eval.ingestion import IngestionLimits
from evals.runner import git, lock
from evals.runner.results import ResultWriter
from evals.schemas import (
    BenchEnvironment,
    BenchmarkReport,
    BenchMeasurement,
    BootstrapParams,
    LatencySummary,
    Stamp,
)
from evals.scoring.aggregate import latency_summary
from evals.synth.perf import DEFAULT_DENSE, DENSE_SIZES, write_perf
from evals.synth.splits import GENERATED

from .rss import run_child

REPORT_ID = "ingestion-benchmark"
WORKER = Path(__file__).with_name("worker.py")
PERF_DIR = GENERATED / "perf"
IMPLEMENTATIONS = (
    "scanner",
    "python-calamine",
    "openpyxl-ro",
    "openpyxl-ro-reset",
    "openpyxl-full",
)
LIBRARIES = ("python-calamine", "openpyxl", "psutil")
TRIALS = {"padding": 7, "dense": 5, "dense_ingest": 5}
WARMUPS = 1
SHUFFLE_SEED = 0
TRIAL_TIMEOUT_S = 1800.0
RSS_CAP_BYTES = 16 << 30
MIB, GIB = 1 << 20, 1 << 30
BENCH_LIMITS = IngestionLimits(
    max_workbook_bytes=256 * MIB,
    max_declared_part_bytes=GIB,
    max_declared_total_bytes=2 * GIB,
    max_compression_ratio=1000,
    max_inflated_part_bytes=GIB,
    max_inflated_total_bytes=2 * GIB,
    max_cells=20_000_000,
    wall_clock_budget_s=Decimal(1800),
)


class BenchmarkError(RuntimeError):
    """A trial failed or disagreed with the other trials of its implementation and case."""


@dataclass(frozen=True)
class Case:
    name: str
    kind: str  # "padding" or "dense"
    scale: str  # "1x", "10x", "100x", "100k", "1m", "10m"
    path: Path

    @property
    def mode(self) -> str:
        return "ingest" if self.kind in {"padding", "dense_ingest"} else "count"


@dataclass(frozen=True)
class Trial:
    implementation: str
    case: Case
    warmup: bool


@dataclass(frozen=True)
class Outcome:
    trial: Trial
    cells: int
    peak_rss_bytes: int
    base_rss_bytes: int
    work_ns: int
    process_ns: int


def cases_from(labels: Sequence[dict[str, object]], perf_dir: Path) -> list[Case]:
    """Benchmark cases from the labels `write_perf` returns, padding before dense."""
    cases: list[Case] = []
    for label in labels:
        name = str(label["name"])
        if label["kind"] == "padding":
            (path,) = sorted((perf_dir / name).glob("*.xlsx"))
            cases.append(Case(name, "padding", f"{label['factor']}x", path))
        else:
            scale = name.removeprefix("dense-")
            path = perf_dir / f"{name}.xlsx"
            cases.append(Case(name, "dense", scale, path))
            if scale == "100k":
                cases.append(Case(f"{name}-ingest", "dense_ingest", "100k-ingest", path))
    return cases


def plan(
    cases: Sequence[Case], implementations: Sequence[str], seed: int = SHUFFLE_SEED
) -> list[Trial]:
    """Warm-ups first, in a fixed order; then every measured trial, shuffled with ``seed``."""
    warmups = [Trial(impl, case, True) for case in cases for impl in implementations]
    measured = [
        Trial(impl, case, False)
        for case in cases
        for impl in implementations
        for _ in range(TRIALS[case.kind])
    ]
    random.Random(seed).shuffle(measured)  # noqa: S311 - a reproducible order, not a secret
    return [warmup for warmup in warmups for _ in range(WARMUPS)] + measured


def run_trial(trial: Trial, limits: IngestionLimits, rss_cap_bytes: int | None = None) -> Outcome:
    """One fresh-subprocess trial; ``rss_cap_bytes`` needs the bench group's ``psutil``."""
    argv = [
        sys.executable,
        "-I",
        str(WORKER),
        trial.implementation,
        trial.case.mode,
        str(trial.case.path),
        limits.model_dump_json(),
    ]
    child = run_child(argv, TRIAL_TIMEOUT_S, rss_cap_bytes)
    label = f"{trial.implementation} on {trial.case.name}"
    if child.killed is not None or child.returncode != 0:
        tail = child.stderr.strip().splitlines()[-1:] or [""]
        raise BenchmarkError(
            f"{label} failed (exit {child.returncode}, killed: {child.killed}): {tail[0]}"
        )
    data = json.loads(child.stdout)
    return Outcome(
        trial,
        cells=int(data["cells"]),
        peak_rss_bytes=child.peak_rss_bytes,
        base_rss_bytes=int(data["base_rss_bytes"]),
        work_ns=int(data["work_ns"]),
        process_ns=child.process_ns,
    )


def quantile(values: Sequence[int], p: Fraction) -> Fraction:
    """Linear-interpolation quantile over the sorted values (the "inclusive" method)."""
    ordered = sorted(values)
    position = (len(ordered) - 1) * p
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


HALF, Q1, Q3 = Fraction(1, 2), Fraction(1, 4), Fraction(3, 4)


def _ms(nanoseconds: Fraction) -> Decimal:
    value = Decimal(nanoseconds.numerator) / Decimal(nanoseconds.denominator) / Decimal(10**6)
    return value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def _bytes(value: Fraction) -> int:
    return int(Decimal(value.numerator) / Decimal(value.denominator) + Decimal("0.5"))


def summarize(outcomes: Sequence[Outcome]) -> list[BenchMeasurement]:
    """One measurement per (implementation, scale), in implementation and case order."""
    groups: dict[tuple[str, str], list[Outcome]] = {}
    for outcome in outcomes:
        if not outcome.trial.warmup:
            key = (outcome.trial.implementation, outcome.trial.case.scale)
            groups.setdefault(key, []).append(outcome)
    measurements: list[BenchMeasurement] = []
    for (implementation, scale), group in groups.items():
        cells = {outcome.cells for outcome in group}
        if len(cells) != 1:
            raise BenchmarkError(f"{implementation} at {scale}: cell counts differ: {cells}")
        peak = [o.peak_rss_bytes for o in group]
        work = [o.work_ns for o in group]
        measurements.append(
            BenchMeasurement(
                implementation=implementation,
                scale=scale,
                trials=len(group),
                cells=cells.pop(),
                peak_rss_bytes_median=_bytes(quantile(peak, HALF)),
                peak_rss_bytes_iqr=_bytes(quantile(peak, Q3) - quantile(peak, Q1)),
                base_rss_bytes_median=_bytes(quantile([o.base_rss_bytes for o in group], HALF)),
                work_ms_median=_ms(quantile(work, HALF)),
                work_ms_iqr=_ms(quantile(work, Q3) - quantile(work, Q1)),
                process_ms_median=_ms(quantile([o.process_ns for o in group], HALF)),
            )
        )
    order = {impl: n for n, impl in enumerate(IMPLEMENTATIONS)}
    scales = {
        scale: n for n, scale in enumerate(("1x", "10x", "100x", "100k-ingest", *DENSE_SIZES))
    }
    return sorted(measurements, key=lambda m: (order[m.implementation], scales[m.scale]))


def speed_ranking(measurements: Sequence[BenchMeasurement]) -> dict[str, tuple[str, ...]]:
    """Per scale, implementations ordered by median work time, fastest first."""
    by_scale: dict[str, list[BenchMeasurement]] = {}
    for m in measurements:
        by_scale.setdefault(m.scale, []).append(m)
    return {
        scale: tuple(m.implementation for m in sorted(group, key=lambda m: m.work_ms_median))
        for scale, group in by_scale.items()
    }


def ranking_notes(ranking: dict[str, tuple[str, ...]]) -> tuple[str, ...]:
    """Generated statements of who is faster than the scanner, from the ranking alone."""
    notes: list[str] = []
    for scale, order in ranking.items():
        if "scanner" not in order:
            continue
        faster = order[: order.index("scanner")]
        if faster:
            notes.append(
                f"{scale}: faster than the scanner by median work time: {', '.join(faster)}"
            )
        else:
            notes.append(f"{scale}: the scanner has the lowest median work time")
    return tuple(notes)


FIXED_NOTES = (
    "Peak RSS is the os.wait4 maximum resident set of each trial's fresh python -I subprocess.",
    "work_ms covers opening the workbook and iterating every sheet after all imports; "
    "process_ms is spawn to exit, measured by the parent.",
    "Padding cases run the scanner's ingest_package (full DocumentIR); dense cases run "
    "count_workbook_cells. Libraries count non-empty values.",
    "The scanner runs with scanner_limits: the 100x padded styles part exceeds the default "
    "200:1 ratio cap and the 10M-cell sheet exceeds the default cell and size caps.",
)


def hardware() -> str:
    machine = platform.machine()
    if platform.system() == "Darwin":

        def sysctl(name: str) -> str:
            result = subprocess.run(
                ["/usr/sbin/sysctl", "-n", name], capture_output=True, text=True, check=True
            )
            return result.stdout.strip()

        cpu, cores, memory = (
            sysctl(n) for n in ("machdep.cpu.brand_string", "hw.ncpu", "hw.memsize")
        )
        return f"{cpu}, {cores} logical CPUs, {int(memory) >> 30} GiB, {machine}"
    cpu = machine
    memory = ""
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.partition(":")[2].strip()
                break
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal"):
                memory = f", {int(line.split()[1]) >> 20} GiB"
                break
    except OSError:
        pass
    return f"{cpu}, {os.cpu_count()} logical CPUs{memory}, {machine}"


def environment() -> BenchEnvironment:
    return BenchEnvironment(
        hardware=hardware(),
        os=platform.platform(),
        python=f"{platform.python_implementation()} {platform.python_version()}",
        expat=pyexpat.EXPAT_VERSION,
        zlib=zlib.ZLIB_RUNTIME_VERSION,
        libraries={name: importlib.metadata.version(name) for name in LIBRARIES},
    )


def bench_stamp(
    root: Path,
    labels: Sequence[dict[str, object]],
    outcomes: Sequence[Outcome],
    own_writes: set[str],
) -> Stamp:
    """The shared `Stamp`: no provider, no cost, machine-dependent reproducibility."""
    # Archive byte sizes depend on the platform's zlib; the rest of a label is deterministic.
    content = [{k: v for k, v in label.items() if k != "bytes"} for label in labels]
    scanner_ms = [
        o.work_ns // 10**6
        for o in outcomes
        if not o.trial.warmup and o.trial.implementation == "scanner"
    ]
    return Stamp(
        git_commit=git.head(root),
        git_dirty=bool(set(git.porcelain(root)) - own_writes),
        dataset_manifest_sha=canonical_sha256(content),
        sealed_test_manifest_sha=lock.load_lock(root).sealed_test_manifest_sha,
        prompt_sha=None,
        schema_sha=None,
        rules_sha=None,
        gate_config_sha=None,
        scorer_version="n/a",
        provider_mode="deterministic",
        recorded_from=None,
        model_requested=None,
        models_returned=(),
        provider_capabilities={},
        pricing_sha=None,
        cost_usd=Decimal(0),
        n_packages=len(labels),
        n_gold_items=0,
        n_negatives=0,
        n_llm_calls=0,
        latency_ms=LatencySummary.model_validate(latency_summary(scanner_ms)),
        bootstrap=BootstrapParams(B=1, seed=SHUFFLE_SEED),  # no resampling; seed of the shuffle
        python=platform.python_version(),
        platform=platform.platform(),
        uv_lock_sha=sha256_hex((root / "uv.lock").read_bytes()),
        reproducible_offline="machine-dependent",
        created_at=datetime.now(UTC),
    )


def run_benchmark(
    root: Path,
    *,
    dense: bool,
    scratch: bool,
    perf_dir: Path | None = None,
    implementations: Sequence[str] = IMPLEMENTATIONS,
    progress: Callable[[str], None] = print,
) -> tuple[BenchmarkReport, Path]:
    """Generate the perf split, run every trial, and write the stamped report."""
    writer = ResultWriter(root, scratch=scratch)  # a tracked write refuses a dirty tree now
    perf = perf_dir or root / PERF_DIR
    labels = write_perf(perf, dense=(*DEFAULT_DENSE, "10m") if dense else DEFAULT_DENSE)
    trials = plan(cases_from(labels, perf), implementations)
    outcomes: list[Outcome] = []
    for n, trial in enumerate(trials, start=1):
        outcome = run_trial(trial, BENCH_LIMITS, RSS_CAP_BYTES)
        outcomes.append(outcome)
        progress(
            f"bench: {n}/{len(trials)} {'warm-up ' if trial.warmup else ''}"
            f"{trial.implementation} {trial.case.scale}: {outcome.cells} cells, "
            f"{outcome.peak_rss_bytes / 1e6:.1f} MB, {outcome.work_ns / 1e6:.0f} ms"
        )
    measurements = summarize(outcomes)
    ranking = speed_ranking(measurements)
    report = BenchmarkReport(
        report_id=REPORT_ID,
        stamp=bench_stamp(root, labels, outcomes, writer.written),
        environment=environment(),
        measurements=tuple(measurements),
        speed_ranking=ranking,
        scanner_limits=json.loads(BENCH_LIMITS.model_dump_json()),
        notes=(*FIXED_NOTES, *ranking_notes(ranking)),
    )
    return report, writer.write(report)
