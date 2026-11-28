"""Scanner peak RSS in fresh ``python -I`` subprocesses, for the slope tests (SPEC §4.2)."""

from __future__ import annotations

import statistics
from pathlib import Path

from doc_extract_eval.ingestion import IngestionLimits
from evals.bench.ingest import Case, Trial, run_trial

SLOPE_BYTES = 5_000_000  # ≤ 5 MB (10^6 bytes) of peak-RSS growth across a scale range
TRIALS = 3


def scanner_peak_rss(path: Path, kind: str, limits: IngestionLimits) -> int:
    """Median peak RSS of the scanner over `TRIALS` fresh subprocesses."""
    case = Case(path.stem, kind, path.stem, path)
    peaks = [run_trial(Trial("scanner", case, False), limits).peak_rss_bytes for _ in range(TRIALS)]
    return int(statistics.median(peaks))
