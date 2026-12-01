"""Evaluation models of SPEC §2: `EvalReport`, `BenchmarkReport`, `Stamp`, `Metrics`, `Contrast`.

They live outside the product package so the product never ships its own
grader. Like the product models, they are frozen, reject unknown fields, and
serialize every `Decimal` as a canonical string.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, JsonValue, StringConstraints

from doc_extract_eval.domain.models import Dec, DomainModel, NonNegDec, NonNegInt, Sha256Hex

GitCommit = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
Split = Literal[
    "dev", "pilot", "test", "test_redraw", "test_v2", "twins_dev", "twins_test", "external_q60"
]


class LatencySummary(DomainModel):
    p50: NonNegInt
    p95: NonNegInt
    max: NonNegInt


class BootstrapParams(DomainModel):
    B: Annotated[int, Field(ge=1)]
    seed: int


class Stamp(DomainModel):
    """Provenance of one result: commit, clean-tree flag, hashes, versions, cost, and counts."""

    git_commit: GitCommit
    git_dirty: bool  # tracked results must carry False; scratch results may not
    dataset_manifest_sha: Sha256Hex
    sealed_test_manifest_sha: Sha256Hex | Literal["TBD"]
    prompt_sha: Sha256Hex | None
    schema_sha: Sha256Hex | None
    rules_sha: Sha256Hex | None  # None for arms without rules
    gate_config_sha: Sha256Hex | None
    scorer_version: str
    provider_mode: Literal["deterministic", "replay", "live"]
    recorded_from: Literal["live"] | None
    model_requested: str | None
    models_returned: tuple[str, ...]
    provider_capabilities: dict[str, JsonValue]
    pricing_sha: Sha256Hex | None
    cost_usd: NonNegDec
    n_packages: NonNegInt
    n_gold_items: NonNegInt
    n_negatives: NonNegInt
    n_llm_calls: NonNegInt
    latency_ms: LatencySummary
    bootstrap: BootstrapParams
    python: str
    platform: str
    uv_lock_sha: Sha256Hex
    reproducible_offline: bool | Literal["machine-dependent"]
    created_at: datetime


class ArmMetrics(DomainModel):
    """One arm's §6.5 blocks. The block contents are filled by the scorer and statistics."""

    f1: dict[str, JsonValue]
    outcome_codes: dict[str, JsonValue]
    abstention: dict[str, JsonValue]
    injection: dict[str, JsonValue]
    cost: dict[str, JsonValue]
    escalation: dict[str, JsonValue]
    gate: dict[str, JsonValue]
    business: dict[str, JsonValue]


class Metrics(DomainModel):
    """Per-arm metric blocks: the only section the reproduction gate compares."""

    arms: dict[str, ArmMetrics]


Verdict = Literal["confirmed", "falsified", "inconclusive", "not_testable", "underpowered"]


class Contrast(DomainModel):
    hypothesis_id: str
    a: str
    b: str
    delta: Dec
    ci95: tuple[Dec, Dec]
    p_perm: Dec | None
    p_holm: Dec | None
    verdict: Verdict


class EvalReport(DomainModel):
    report_id: str
    stamp: Stamp
    split: Split
    metrics: Metrics
    contrasts: tuple[Contrast, ...]


class BenchEnvironment(DomainModel):
    hardware: str
    os: str
    python: str
    expat: str
    zlib: str
    libraries: dict[str, str] = Field(default_factory=dict)  # measured library -> version


class BenchMeasurement(DomainModel):
    """One implementation at one scale: medians and IQRs over the measured trials."""

    implementation: str
    scale: str
    trials: Annotated[int, Field(ge=1)]
    cells: NonNegInt  # non-empty cells the implementation reported (equal in every trial)
    peak_rss_bytes_median: NonNegInt  # os.wait4 peak RSS of the trial's fresh subprocess
    peak_rss_bytes_iqr: NonNegInt
    base_rss_bytes_median: NonNegInt  # the child's own peak after imports, before the work
    work_ms_median: NonNegDec  # open plus full iteration, inside the child
    work_ms_iqr: NonNegDec
    process_ms_median: NonNegDec  # spawn to exit, measured by the parent


class BenchmarkReport(DomainModel):
    report_id: str
    stamp: Stamp
    environment: BenchEnvironment
    measurements: tuple[BenchMeasurement, ...]
    speed_ranking: dict[str, tuple[str, ...]] = Field(default_factory=dict)  # fastest first
    scanner_limits: dict[str, JsonValue] = Field(default_factory=dict)
    notes: tuple[str, ...] = ()


class SummaryStamp(DomainModel):
    """Provenance of the confirmatory summary; its analysis is a pure function of its inputs."""

    git_commit: GitCommit
    git_dirty: bool
    created_at: datetime
    reproducible_offline: Literal[True]


class SummaryInput(DomainModel):
    """One committed result the analysis read, bound to the exact bytes of its metrics."""

    report_id: str
    split: Split
    metrics_sha: Sha256Hex


class ConfirmatorySummary(DomainModel):
    """H1-H5 verdicts and the ADR-003 descriptive analyses over the committed results."""

    report_id: Literal["confirmatory-summary"]
    stamp: SummaryStamp
    inputs: tuple[SummaryInput, ...]
    analysis: dict[str, JsonValue]
