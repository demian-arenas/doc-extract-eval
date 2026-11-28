"""Isolated worker invoking official ``llama-extract-bench==1.0.0`` (SPEC §6.7).

Executed inside the ``external-score`` dependency group via::

    uv run --frozen --isolated --no-default-groups --group external-score \
        python -m evals.external._scorer_worker --input IN.json --output OUT.json

Never imported by ``src/`` or executed during default offline CI.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any


def _score_batch(jobs: Sequence[dict[str, Any]]) -> dict[str, Any]:
    from extract_bench.evaluation.score_case import (
        load_extract_test_case,
        score_extract_prediction,
    )

    version = importlib.metadata.version("llama-extract-bench")
    results: list[dict[str, Any]] = []
    for job in jobs:
        test_json = Path(job["test_json_path"])
        pdf_path = Path(job["pdf_path"])
        case = load_extract_test_case(test_json, source_file=pdf_path)
        t0 = time.perf_counter()
        scored = score_extract_prediction(case, job["prediction"])
        runtime_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        metrics = scored.get("metrics") or {}
        results.append(
            {
                "doc_id": job["doc_id"],
                "arm": job.get("arm"),
                "scorable": bool(scored.get("scorable")),
                "n_field_rules": len(case.get_extract_field_rules()),
                "precision": float(metrics.get("extract_unified_value_precision", 0.0)),
                "recall": float(metrics.get("extract_unified_value_recall", 0.0)),
                "f1": float(metrics.get("extract_unified_value_f1", 0.0)),
                "runtime_ms": runtime_ms,
            }
        )
    return {
        "scorer_package": f"llama-extract-bench=={version}",
        "results": results,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.external._scorer_worker")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    jobs = json.loads(args.input.read_text(encoding="utf-8"))
    payload = _score_batch(jobs)
    args.output.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
