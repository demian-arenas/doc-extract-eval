"""Streaming ceiling: scanner peak RSS is flat across padding and dense scales (AC #5).

Each measurement is the median of three fresh ``python -I`` subprocesses, read
with ``os.wait4``. The 10M-cell case runs under ``-m bench`` (`make bench`).
"""

from __future__ import annotations

import resource
import sys
from pathlib import Path

import pytest

from doc_extract_eval.ingestion import IngestionLimits
from evals.bench.rss import RSS_UNIT, run_child
from evals.synth.perf import DENSE_SIZES, padding_packages, write_dense
from evals.synth.xlsx import write_xlsx
from tests.rss_support import SLOPE_BYTES, scanner_peak_rss

# The 100x padded styles part compresses past the default 200:1 ratio cap; nothing else is raised.
PADDING_LIMITS = IngestionLimits(max_compression_ratio=1000)


def test_wait4_reports_this_platforms_rss_unit() -> None:
    # ru_maxrss is bytes on macOS and KiB on Linux; a wrong RSS_UNIT is off by 1024x.
    # On Linux, execve() preserves the parent's hiwater_rss floor in wait4's ru_maxrss,
    # so the upper bound allows for pytest's own RSS while still catching a 1024x unit bug.
    touched = 64 << 20
    parent_rss = (
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * RSS_UNIT
        if sys.platform == "linux"
        else 0
    )
    child = run_child([sys.executable, "-I", "-c", f"data = b'x' * {touched}"], timeout_s=60)
    assert child.returncode == 0, child.stderr
    assert touched <= child.peak_rss_bytes < max(touched, parent_rss) + 128_000_000


def test_padding_does_not_raise_peak_rss(tmp_path: Path) -> None:
    peaks = {}
    for model in padding_packages((1, 100)):
        path = tmp_path / f"{model.package_id}.xlsx"
        path.write_bytes(write_xlsx(model))
        peaks[model.package_id] = scanner_peak_rss(path, "padding", PADDING_LIMITS)
    growth = peaks["perf-padding-100x"] - peaks["perf-padding-1x"]
    assert growth <= SLOPE_BYTES, peaks


@pytest.fixture(scope="module")
def dense(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    folder = tmp_path_factory.mktemp("dense")
    paths = {key: folder / f"dense-{key}.xlsx" for key in ("100k", "1m")}
    for key, path in paths.items():
        write_dense(path, DENSE_SIZES[key])
    return paths


def test_value_dense_cells_do_not_raise_counting_peak_rss(dense: dict[str, Path]) -> None:
    limits = IngestionLimits()  # 1M cells fit the default caps
    peaks = {key: scanner_peak_rss(path, "dense", limits) for key, path in dense.items()}
    assert peaks["1m"] - peaks["100k"] <= SLOPE_BYTES, peaks
