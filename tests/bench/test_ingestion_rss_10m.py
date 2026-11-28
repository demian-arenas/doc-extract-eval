"""Counting-mode peak RSS from 100k to 10M value cells (SPEC §4.2); opt-in: `make bench`."""

from __future__ import annotations

from pathlib import Path

import pytest

from evals.bench.ingest import BENCH_LIMITS
from evals.synth.perf import DENSE_SIZES, write_dense
from tests.rss_support import SLOPE_BYTES, scanner_peak_rss

pytestmark = pytest.mark.bench


def test_ten_million_cells_do_not_raise_counting_peak_rss(tmp_path: Path) -> None:
    peaks = {}
    for key in ("100k", "10m"):
        path = tmp_path / f"dense-{key}.xlsx"
        write_dense(path, DENSE_SIZES[key])
        peaks[key] = scanner_peak_rss(path, "dense", BENCH_LIMITS)
    assert peaks["10m"] - peaks["100k"] <= SLOPE_BYTES, peaks
