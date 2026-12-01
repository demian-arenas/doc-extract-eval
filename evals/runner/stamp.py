"""The `Stamp` builder: provenance for one result (SPEC §2, ADR-002 §4)."""

from __future__ import annotations

import platform
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import JsonValue

from doc_extract_eval.domain.canonical import canonical_sha256, sha256_hex
from doc_extract_eval.domain.models import ExtractionRun, RunConfig
from evals.schemas import BootstrapParams, LatencySummary, Stamp
from evals.scoring import SCORER_VERSION
from evals.scoring.aggregate import latency_summary
from evals.stats.resampling import SEED, B
from evals.synth.gold import PackageGold

from . import git

ProviderMode = Literal["deterministic", "replay", "live"]
# A report mixing modes carries its least reproducible one.
_MODE_ORDER: tuple[ProviderMode, ...] = ("deterministic", "replay", "live")


class StampError(ValueError):
    """The runs of one report disagree on a value the stamp records once."""


def _single(name: str, values: Iterable[str | None]) -> str | None:
    distinct = sorted({v for v in values if v is not None})
    if len(distinct) > 1:
        raise StampError(f"runs disagree on {name}: {distinct}; split them into separate reports")
    return distinct[0] if distinct else None


def _per_arm(name: str, configs: Sequence[RunConfig]) -> str | None:
    """A hash that legitimately differs between arms (each arm's call types).

    The runs of one arm must agree on it. When the arms carry more than one
    value, the stamp records the lineup hash: the canonical SHA-256 of
    ``{"lineup": {arm: value}}``, which anyone can recompute from the arms.
    """
    by_arm: dict[str, str | None] = {}
    for config in configs:
        value = getattr(config, name)
        if by_arm.setdefault(config.arm, value) != value:
            raise StampError(f"runs of arm {config.arm!r} disagree on {name}")
    distinct = {v for v in by_arm.values() if v is not None}
    if len(distinct) <= 1:
        return distinct.pop() if distinct else None
    return canonical_sha256({"lineup": dict(sorted(by_arm.items()))})


def _pair_key(run: ExtractionRun) -> tuple[str, int, str]:
    """One package's calls: a verified arm shares the key of its unverified partner."""
    return (
        run.package.semantic_sha256,
        run.config.repeat_index,
        run.config.arm.removesuffix("_verified"),
    )


def _spend_usd(runs: Sequence[ExtractionRun]) -> Decimal:
    """Recorded LLM spend, counting each package's calls once per verified/unverified pair.

    A verified arm replays the exact calls of its unverified partner (``llm_only`` and
    ``llm_only_verified``, ``hybrid`` and ``hybrid_verified``, ...), so both runs carry
    the same ``cost.total_usd``; summing every run would double-count the spend.
    """
    spend: dict[tuple[str, int, str], Decimal] = {}
    for run in runs:
        key = _pair_key(run)
        spend[key] = max(spend.get(key, Decimal(0)), run.cost.total_usd)
    return sum(spend.values(), Decimal(0))


def _llm_calls(runs: Sequence[ExtractionRun]) -> int:
    """LLM calls, counting each package's calls once per verified/unverified pair."""
    calls: dict[tuple[str, int, str], int] = {}
    for run in runs:
        key = _pair_key(run)
        calls[key] = max(calls.get(key, 0), sum(s.llm_calls for s in run.cost.stages))
    return sum(calls.values())


def build_stamp(
    *,
    root: Path,
    runs: Sequence[ExtractionRun],
    golds: Sequence[PackageGold],
    dataset_manifest_sha: str,
    sealed_test_manifest_sha: str,
    provider_capabilities: Mapping[str, JsonValue] | None = None,
    recorded_from: Literal["live"] | None = None,
    reproducible_offline: bool | Literal["machine-dependent"] | None = None,
    created_at: datetime | None = None,
    own_writes: Collection[str] = (),
) -> Stamp:
    """Stamp the runs and gold of one report from the repository at ``root``.

    Every hash comes from the run configs, which must agree on it (a hash is None
    only when no run carries one, as for arms without rules). `prompt_sha` and
    `schema_sha` may differ between arms; a lineup records their lineup hash
    (`_per_arm`). ``provider_mode`` is
    the least reproducible mode among the runs. ``reproducible_offline`` defaults
    to True unless a run was live. ``own_writes`` are paths this run already wrote
    (`ResultWriter.written`, such as the sealed access log); they do not make the
    tree dirty.
    """
    configs = [run.config for run in runs]
    modes = {c.provider_mode for c in configs} or {"deterministic"}
    mode = max(modes, key=_MODE_ORDER.index)
    latencies = [sum(s.latency_ms for s in run.cost.stages) for run in runs]
    summary = latency_summary(latencies)
    packages = {g.package_id: g for g in golds}
    return Stamp(
        git_commit=git.head(root),
        git_dirty=bool(set(git.porcelain(root)) - set(own_writes)),
        dataset_manifest_sha=dataset_manifest_sha,
        sealed_test_manifest_sha=sealed_test_manifest_sha,
        prompt_sha=_per_arm("prompt_sha", configs),
        schema_sha=_per_arm("schema_sha", configs),
        rules_sha=_single("rules_sha", (c.rules_sha for c in configs)),
        gate_config_sha=_single("gate_config_sha", (c.gate_config_sha for c in configs)),
        scorer_version=SCORER_VERSION,
        provider_mode=mode,
        recorded_from=recorded_from,
        model_requested=_single("model_requested", (c.model_requested for c in configs)),
        models_returned=tuple(sorted({m for run in runs for m in run.models_returned})),
        provider_capabilities=dict(provider_capabilities or {}),
        pricing_sha=_single("pricing_sha", (c.pricing_sha for c in configs)),
        cost_usd=_spend_usd(runs),
        n_packages=len(packages),
        n_gold_items=sum(len(g.items) for g in packages.values()),
        n_negatives=sum(len(g.negatives) for g in packages.values()),
        n_llm_calls=_llm_calls(runs),
        latency_ms=LatencySummary.model_validate(summary),
        bootstrap=BootstrapParams(B=B, seed=SEED),
        python=platform.python_version(),
        platform=platform.platform(),
        uv_lock_sha=sha256_hex((root / "uv.lock").read_bytes()),
        reproducible_offline=mode != "live"
        if reproducible_offline is None
        else reproducible_offline,
        created_at=created_at or datetime.now(UTC),
    )
