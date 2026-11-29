"""Official ExtractBench scoring wrapper: ``python -m evals external score`` (SPEC §6.7).

The official ``llama-extract-bench==1.0.0`` scorer (``score_extract_prediction``)
is the sole scorer of this track; the project's procurement scorer never scores
ExtractBench. To keep the default virtual environment clean, scoring runs inside
an isolated ``uv run --frozen --isolated --no-default-groups --group external-score``
subprocess.

Committed reports validate against `EvalReport` with ``split="external_q60"``
and ``reproducible_offline=False``. Smoke scoring of ``expected_output`` against
itself writes only to ``evals/results/scratch/`` and is never committed.
"""

from __future__ import annotations

import json
import platform
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import JsonValue

from doc_extract_eval.domain.canonical import sha256_hex
from evals.runner import git, lock
from evals.runner.results import SCRATCH, ResultWriter
from evals.schemas import (
    ArmMetrics,
    BootstrapParams,
    Contrast,
    EvalReport,
    LatencySummary,
    Metrics,
    Stamp,
)
from evals.scoring.aggregate import latency_summary, rate
from evals.stats.protocol import REPORT_QUANTUM, ExternalInput, evaluate
from evals.stats.resampling import SEED, B

from .fetch import case_paths
from .select import (
    DEFAULT_DATA_DIR,
    DEFAULT_MANIFEST,
    PINNED_SCORER_PACKAGE,
    load_manifest,
)

SCORER_MODULE = "evals.external._scorer_worker"
DEFAULT_ISOLATED_SCORER_CMD: tuple[str, ...] = (
    "uv",
    "run",
    "--frozen",
    "--isolated",
    "--no-default-groups",
    "--group",
    "external-score",
    "python",
    "-m",
    SCORER_MODULE,
)


class ExternalScoreError(RuntimeError):
    """The isolated official ExtractBench scorer failed or returned malformed output."""


@dataclass(frozen=True)
class SmokeResult:
    """Result of scoring ``expected_output`` against itself (scratch only, never committed)."""

    manifest_id: str
    manifest_sha256: str
    scorer_package: str
    n_documents: int
    n_scorable: int
    mean_precision: Decimal
    mean_recall: Decimal
    mean_f1: Decimal
    min_f1: Decimal
    scratch_path: Path


def _dec(value: float | Decimal | str) -> Decimal:
    return Decimal(str(value)).quantize(REPORT_QUANTUM, rounding=ROUND_HALF_UP)


def _mean_dec(values: Sequence[Decimal]) -> Decimal:
    if not values:
        return Decimal("0").quantize(REPORT_QUANTUM)
    return (sum(values, Decimal(0)) / Decimal(len(values))).quantize(
        REPORT_QUANTUM, rounding=ROUND_HALF_UP
    )


def invoke_official_scorer(
    jobs: Sequence[dict[str, Any]],
    root: Path,
    *,
    scorer_cmd: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Invoke the isolated ``llama-extract-bench==1.0.0`` worker over ``jobs``."""
    base_cmd = list(scorer_cmd or DEFAULT_ISOLATED_SCORER_CMD)
    with tempfile.TemporaryDirectory(prefix="dee-eb-score-") as tmpdir:
        tmp = Path(tmpdir)
        in_path = tmp / "jobs.json"
        out_path = tmp / "scores.json"
        in_path.write_text(json.dumps(list(jobs)), encoding="utf-8")
        proc = subprocess.run(
            [*base_cmd, "--input", str(in_path), "--output", str(out_path)],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout).strip().splitlines()[-10:]
            raise ExternalScoreError(
                f"official ExtractBench scorer exited with code {proc.returncode}: "
                + " | ".join(tail)
            )
        if not out_path.is_file():
            raise ExternalScoreError("official ExtractBench scorer produced no output file")
        data: dict[str, Any] = json.loads(out_path.read_text(encoding="utf-8"))
        return data


def _build_arm_metrics(
    arm_docs: Sequence[dict[str, Any]],
    doc_scores: Sequence[dict[str, Any]],
) -> ArmMetrics:
    by_id = {str(s["doc_id"]): s for s in doc_scores}
    precisions: list[Decimal] = []
    recalls: list[Decimal] = []
    f1s: list[Decimal] = []
    per_split: dict[str, list[dict[str, Any]]] = {}
    per_domain: dict[str, list[dict[str, Any]]] = {}
    per_package: dict[str, JsonValue] = {}
    per_document: dict[str, JsonValue] = {}  # official per-document scores: the H5 test inputs
    outcomes: dict[str, int] = {}

    total_leaves = non_null = verified = downgraded = skipped = 0
    usd_total = Decimal(0)
    prompt_tok = cached_tok = completion_tok = reasoning_tok = llm_calls = 0
    latencies: list[int] = []

    for doc in arm_docs:
        doc_id = str(doc["doc_id"])
        scored = by_id[doc_id]
        p = _dec(scored["precision"])
        r = _dec(scored["recall"])
        f = _dec(scored["f1"])
        precisions.append(p)
        recalls.append(r)
        f1s.append(f)
        per_split.setdefault(str(doc["split"]), []).append(scored)
        per_domain.setdefault(str(doc["domain"]), []).append(scored)
        per_package[doc_id] = f"{f:f}"
        per_document[doc_id] = {"precision": f"{p:f}", "recall": f"{r:f}", "f1": f"{f:f}"}
        outcome = str(doc["outcome"])
        outcomes[outcome] = outcomes.get(outcome, 0) + 1

        ls = doc.get("leaf_stats") or {}
        total_leaves += int(ls.get("total_leaves", 0))
        non_null += int(ls.get("non_null_leaves", 0))
        verified += int(ls.get("verified_leaves", 0))
        downgraded += int(ls.get("downgraded_leaves", 0))
        skipped += int(ls.get("skipped_bool_or_null", 0))

        usd_total += Decimal(str(doc["cost_usd"]))
        prompt_tok += int(doc["prompt_tokens"])
        cached_tok += int(doc["cached_prompt_tokens"])
        completion_tok += int(doc["completion_tokens"])
        reasoning_tok += int(doc["reasoning_tokens"])
        llm_calls += int(doc["llm_calls"])
        latencies.append(int(doc["latency_ms"]))

    def group_summary(items: Sequence[dict[str, Any]]) -> dict[str, JsonValue]:
        gp = [_dec(x["precision"]) for x in items]
        gr = [_dec(x["recall"]) for x in items]
        gf = [_dec(x["f1"]) for x in items]
        return {
            "n_documents": len(items),
            "precision": f"{_mean_dec(gp):f}",
            "recall": f"{_mean_dec(gr):f}",
            "f1": f"{_mean_dec(gf):f}",
        }

    n_docs = len(arm_docs)
    return ArmMetrics(
        f1={
            "overall": {
                "precision": f"{_mean_dec(precisions):f}",
                "recall": f"{_mean_dec(recalls):f}",
                "f1": f"{_mean_dec(f1s):f}",
                "n_documents": n_docs,
                "n_scorable": sum(1 for s in doc_scores if s["scorable"]),
            },
            "per_split": {k: group_summary(v) for k, v in sorted(per_split.items())},
            "per_domain": {k: group_summary(v) for k, v in sorted(per_domain.items())},
            "per_package": per_package,
            "per_document": per_document,
            "rows": {"recall": "n/a"},
        },
        outcome_codes={"by_call_outcome": dict(sorted(outcomes.items()))},
        abstention={
            "total_leaves": total_leaves,
            "non_null_leaves": non_null,
            "verified_leaves": verified,
            "downgraded_leaves": downgraded,
            "skipped_bool_or_null": skipped,
            "downgrade_rate": rate(Fraction(downgraded, non_null)) if non_null else "0.000000",
        },
        injection={"available": False},
        cost={
            "usd_total": f"{usd_total:f}",
            "llm_usd": f"{usd_total:f}",
            "usd_per_100_packages": rate(Fraction(usd_total) * 100 / max(n_docs, 1)),
            "prompt_tokens": prompt_tok,
            "cached_prompt_tokens": cached_tok,
            "completion_tokens": completion_tok,
            "reasoning_tokens": reasoning_tok,
            "llm_calls": llm_calls,
            "calls_per_package": rate(Fraction(llm_calls, max(n_docs, 1))),
            "latency_ms": latency_summary(latencies),
            "latency_source": ["recorded"],
        },
        escalation={"available": False, "units_by_outcome": dict(sorted(outcomes.items()))},
        gate={"available": False},
        business={"available": False},
    )


def score_external_run(
    run_dir: Path,
    root: Path,
    *,
    scratch: bool = False,
    scorer_cmd: Sequence[str] | None = None,
    created_at: datetime | None = None,
) -> tuple[EvalReport, Path]:
    """Score ``run_dir/predictions.json`` via official ExtractBench and write the report."""
    predictions_path = run_dir / "predictions.json"
    if not predictions_path.is_file():
        raise ExternalScoreError(f"missing {predictions_path}; run `external run` first")
    bundle: dict[str, Any] = json.loads(predictions_path.read_bytes())
    arms_data: dict[str, list[dict[str, Any]]] = bundle["arms"]

    jobs: list[dict[str, Any]] = []
    for arm, docs in sorted(arms_data.items()):
        for doc in docs:
            jobs.append(
                {
                    "arm": arm,
                    "doc_id": doc["doc_id"],
                    "pdf_path": doc["pdf_path"],
                    "test_json_path": doc["test_json_path"],
                    "prediction": doc["prediction"],
                }
            )

    writer = ResultWriter(root, scratch=scratch)
    scored_payload = invoke_official_scorer(jobs, root, scorer_cmd=scorer_cmd)
    scorer_package = str(scored_payload.get("scorer_package") or PINNED_SCORER_PACKAGE)
    results_by_arm: dict[str, list[dict[str, Any]]] = {arm: [] for arm in arms_data}
    for row in scored_payload["results"]:
        results_by_arm[str(row["arm"])].append(row)

    arm_blocks: dict[str, ArmMetrics] = {}
    all_latencies: list[int] = []
    total_cost = Decimal(0)
    total_calls = 0
    total_rules = 0

    for arm in sorted(arms_data):
        arm_docs = arms_data[arm]
        arm_scores = results_by_arm[arm]
        arm_blocks[arm] = _build_arm_metrics(arm_docs, arm_scores)
        all_latencies.extend(int(d["latency_ms"]) for d in arm_docs)
        total_cost += sum((Decimal(str(d["cost_usd"])) for d in arm_docs), Decimal(0))
        total_calls += sum(int(d["llm_calls"]) for d in arm_docs)
        if total_rules == 0:
            total_rules = sum(int(s["n_field_rules"]) for s in arm_scores)

    contrasts: tuple[Contrast, ...] = ()
    if "llm_only" in results_by_arm and "llm_only_verified" in results_by_arm:
        unv_by_id = {str(s["doc_id"]): s for s in results_by_arm["llm_only"]}
        ver_by_id = {str(s["doc_id"]): s for s in results_by_arm["llm_only_verified"]}
        shared_ids = sorted(set(unv_by_id) & set(ver_by_id))
        if shared_ids:
            h5 = ExternalInput(
                precision_verified=[_dec(ver_by_id[i]["precision"]) for i in shared_ids],
                precision_unverified=[_dec(unv_by_id[i]["precision"]) for i in shared_ids],
                f1_verified=[_dec(ver_by_id[i]["f1"]) for i in shared_ids],
                f1_unverified=[_dec(unv_by_id[i]["f1"]) for i in shared_ids],
            )
            contrasts = evaluate(h5=h5).contrasts

    stamp = Stamp(
        git_commit=git.head(root),
        git_dirty=bool(set(git.porcelain(root)) - writer.written),
        dataset_manifest_sha=str(bundle["manifest_sha256"]),
        sealed_test_manifest_sha=lock.load_lock(root).sealed_test_manifest_sha,
        prompt_sha=str(bundle["prompt_sha"]),
        schema_sha=str(bundle["schema_sha"]),
        rules_sha=None,
        gate_config_sha=None,
        scorer_version=scorer_package,
        provider_mode=cast(Literal["deterministic", "replay", "live"], bundle["provider_mode"]),
        recorded_from=cast(Literal["live"] | None, bundle.get("recorded_from")),
        model_requested=str(bundle["model_requested"]),
        models_returned=tuple(str(m) for m in bundle.get("models_returned") or ()),
        provider_capabilities=dict(bundle.get("provider_capabilities") or {}),
        pricing_sha=str(bundle["pricing_sha"]),
        cost_usd=total_cost,
        n_packages=int(bundle["n_documents"]),
        n_gold_items=total_rules,
        n_negatives=0,
        n_llm_calls=total_calls,
        latency_ms=LatencySummary.model_validate(latency_summary(all_latencies)),
        bootstrap=BootstrapParams(B=B, seed=SEED),
        python=platform.python_version(),
        platform=platform.platform(),
        uv_lock_sha=sha256_hex((root / "uv.lock").read_bytes()),
        reproducible_offline=False,
        created_at=created_at or datetime.now(UTC),
    )
    report = EvalReport(
        report_id=str(bundle["report_id"]),
        stamp=stamp,
        split="external_q60",
        metrics=Metrics(arms=arm_blocks),
        contrasts=contrasts,
    )
    written_path = writer.write(report)
    return report, written_path


def smoke_score_expected(
    root: Path,
    *,
    manifest_path: Path | None = None,
    data_dir: Path | None = None,
    limit: int | None = None,
    verify_pinned: bool = True,
    scorer_cmd: Sequence[str] | None = None,
) -> SmokeResult:
    """Offline smoke check: score fetched ``expected_output`` against itself into scratch only.

    The smoke output lands exclusively under ``evals/results/scratch/`` and is
    never committed.
    """
    resolved_manifest = manifest_path or (root / DEFAULT_MANIFEST)
    manifest = load_manifest(resolved_manifest, verify_pinned=verify_pinned)
    resolved_data = data_dir or (root / DEFAULT_DATA_DIR)
    entries = manifest.documents[:limit] if limit is not None else manifest.documents

    jobs: list[dict[str, Any]] = []
    for doc in entries:
        pdf_path, test_path = case_paths(resolved_data, doc.id)
        if not pdf_path.is_file() or not test_path.is_file():
            raise ExternalScoreError(
                f"missing fetched files for {doc.id} under {resolved_data}; "
                "run `external fetch` first"
            )
        test_data = json.loads(test_path.read_bytes())
        jobs.append(
            {
                "arm": "gold_self_check",
                "doc_id": doc.id,
                "pdf_path": str(pdf_path.resolve()),
                "test_json_path": str(test_path.resolve()),
                "prediction": test_data["expected_output"],
            }
        )

    scored = invoke_official_scorer(jobs, root, scorer_cmd=scorer_cmd)
    rows: list[dict[str, Any]] = scored["results"]
    precisions = [_dec(r["precision"]) for r in rows]
    recalls = [_dec(r["recall"]) for r in rows]
    f1s = [_dec(r["f1"]) for r in rows]
    min_f1 = min(f1s, default=Decimal("0.000000"))

    scratch_path = root / SCRATCH / f"{manifest.manifest_id}_scorer_smoke.json"
    scratch_path.parent.mkdir(parents=True, exist_ok=True)
    smoke_doc = {
        "manifest_id": manifest.manifest_id,
        "manifest_sha256": manifest.manifest_sha256,
        "scorer_package": scored.get("scorer_package", PINNED_SCORER_PACKAGE),
        "n_documents": len(rows),
        "n_scorable": sum(1 for r in rows if r["scorable"]),
        "mean_precision": f"{_mean_dec(precisions):f}",
        "mean_recall": f"{_mean_dec(recalls):f}",
        "mean_f1": f"{_mean_dec(f1s):f}",
        "min_f1": f"{min_f1:f}",
        "per_document": rows,
    }
    scratch_path.write_text(
        json.dumps(smoke_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return SmokeResult(
        manifest_id=manifest.manifest_id,
        manifest_sha256=manifest.manifest_sha256,
        scorer_package=str(smoke_doc["scorer_package"]),
        n_documents=len(rows),
        n_scorable=int(smoke_doc["n_scorable"]),
        mean_precision=_mean_dec(precisions),
        mean_recall=_mean_dec(recalls),
        mean_f1=_mean_dec(f1s),
        min_f1=min_f1,
        scratch_path=scratch_path,
    )
