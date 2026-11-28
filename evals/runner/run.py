"""`python -m evals run`: the five arms over a synthetic split (SPEC §6.6).

A run is fully named by its `RunSpec`, and the spec is encoded in the report's
`report_id`, so `verify-results` can re-run any replayed report offline.

`deterministic` needs no provider. `replay` scores every LLM arm from the
cassette and never reaches the network. `live` first records the cassette: a
verified arm sends the same requests as its unverified sibling, so the first
arm of each pair (`llm_only`, `hybrid`) records the pair, under one invocation
cap `--max-usd`. Records already in the cassette are replayed instead of
re-sent, and each new record is saved to the cassette file as soon as it
arrives, so an interrupted live run loses no paid response.
The report itself is always produced by replaying that cassette
(`provider_mode="replay"`, `recorded_from="live"`), as for a committed result.
Hybrid arms also fill the gate report: every visible row's `rule_F2`, whether
the deterministic arm got that row wrong, and whether the gate sent it.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal, cast, get_args

import httpx
from pydantic import JsonValue

from doc_extract_eval.domain.canonical import canonical_sha256, decimal_str
from doc_extract_eval.domain.models import (
    WORKBOOK_MEDIA_TYPE,
    Arm,
    CostBlock,
    DocumentIR,
    DocumentRef,
    ExtractionRun,
    PackageRef,
    RunConfig,
    run_id_for,
)
from doc_extract_eval.extraction.deterministic import rules_sha
from doc_extract_eval.extraction.gate import gate_config_sha
from doc_extract_eval.extraction.pipeline import RULE_FREE, ArmOutcome, execute_arm
from doc_extract_eval.extraction.render import Framing, HiddenRendering, prompt_sha, schema_sha
from doc_extract_eval.llm.budget import BudgetGuard
from doc_extract_eval.llm.cassette import (
    Cassette,
    CassetteMissError,
    RecordingTransport,
    ReplayTransport,
)
from doc_extract_eval.llm.openai_compatible import OpenAICompatibleClient
from evals.schemas import EvalReport, Metrics
from evals.scoring.aggregate import GateRow, PackageRecord, aggregate, gate_table, ground
from evals.scoring.score import PackageScore, score_package
from evals.synth.gold import AttackManifest, PackageGold
from evals.synth.splits import MANIFESTS, build_dev, dataset_manifest_sha, pilot_ids

from . import lock
from .pricing import PRICING, PricingEntry, load_pricing
from .results import NotReproducibleError
from .stamp import build_stamp

RunSplit = Literal["dev", "pilot", "twins_dev"]
RunMode = Literal["replay", "live"]
ARMS: tuple[Arm, ...] = (
    "deterministic",
    "llm_only",
    "llm_only_verified",
    "hybrid",
    "hybrid_verified",
)
# A verified arm replays its sibling's requests; live runs record the first arm of each pair.
PAIRS: tuple[tuple[Arm, ...], ...] = (
    ("llm_only", "llm_only_verified"),
    ("hybrid", "hybrid_verified"),
)
DEFAULT_RUN_BUDGET_USD = Decimal("0.25")  # the per-run default, as the service's MAX_USD_PER_RUN
CASSETTES = Path("evals/cassettes/synthetic")
DEV_CAP = "dev"  # the lock's spend_caps_usd key that bounds every live dev, pilot, twins_dev run
# Generator-built IRs never pass through ingestion, so no `IngestionLimits` apply to them.
GENERATOR_LIMITS_SHA = canonical_sha256({"ingestion": None, "ir_source": "generator"})
MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
SEPARATOR = "__"


@dataclass(frozen=True)
class RunSpec:
    """Everything a run's metrics depend on besides the code, the data, and the cassette."""

    split: RunSplit
    arms: tuple[Arm, ...]
    model: str
    framing: Framing = "delimited"
    hidden: HiddenRendering = "omit"
    repeat: int = 0
    budget_usd: Decimal = DEFAULT_RUN_BUDGET_USD
    limit: int | None = None

    def __post_init__(self) -> None:
        if self.split not in get_args(RunSplit):
            raise ValueError(f"run supports splits {list(get_args(RunSplit))}, not {self.split!r}")
        unknown = sorted(set(self.arms) - set(ARMS))
        if not self.arms or unknown:
            raise ValueError(f"run supports arms {list(ARMS)}; got {unknown or 'none'}")
        object.__setattr__(self, "arms", tuple(a for a in ARMS if a in self.arms))
        if not MODEL_ID.match(self.model) or SEPARATOR in self.model:
            raise ValueError(f"model ID {self.model!r} must match {MODEL_ID.pattern} without '__'")
        if self.framing not in get_args(Framing) or self.hidden not in get_args(HiddenRendering):
            raise ValueError(f"unknown framing {self.framing!r} or hidden {self.hidden!r}")
        if self.repeat < 0 or (self.limit is not None and self.limit < 1):
            raise ValueError("repeat must be >= 0 and limit >= 1")
        if not self.budget_usd.is_finite() or self.budget_usd < 0:
            raise ValueError(f"budget_usd must be a non-negative amount, not {self.budget_usd}")

    @property
    def report_id(self) -> str:
        parts = [
            self.split,
            "+".join(self.arms),
            self.model,
            f"{self.framing}-{self.hidden}",
            f"r{self.repeat}",
            f"b{decimal_str(self.budget_usd)}",
        ]
        if self.limit is not None:
            parts.append(f"n{self.limit}")
        return SEPARATOR.join(parts)

    @classmethod
    def from_report_id(cls, report_id: str) -> RunSpec:
        parts = report_id.split(SEPARATOR)
        if len(parts) not in (6, 7):
            raise ValueError(f"report_id {report_id!r} is not a run report_id")
        split, arms, model, rendering, repeat, budget, *rest = parts
        framing, _, hidden = rendering.partition("-")
        try:
            spec = cls(
                split=cast(RunSplit, split),
                arms=tuple(cast(Arm, a) for a in arms.split("+")),
                model=model,
                framing=cast(Framing, framing),
                hidden=cast(HiddenRendering, hidden),
                repeat=int(repeat.removeprefix("r")),
                budget_usd=Decimal(budget.removeprefix("b")),
                limit=int(rest[0].removeprefix("n")) if rest else None,
            )
        except InvalidOperation as error:
            raise ValueError(f"report_id {report_id!r} has no valid budget") from error
        if spec.report_id != report_id:
            raise ValueError(f"report_id {report_id!r} is not canonical ({spec.report_id!r})")
        return spec

    def config(self, arm: Arm, mode: RunMode, pricing_sha: str) -> RunConfig:
        """``arm``'s config; the deterministic arm runs offline, with no model or prompt."""
        llm = arm != "deterministic"
        rules = arm not in RULE_FREE
        return RunConfig(
            arm=arm,
            provider_mode=mode if llm else "deterministic",
            model_requested=self.model if llm else None,
            framing=self.framing,
            hidden_rendering=self.hidden,
            budget_usd=self.budget_usd,
            repeat_index=self.repeat,
            limits_sha=GENERATOR_LIMITS_SHA,
            rules_sha=rules_sha() if rules else None,
            gate_config_sha=gate_config_sha() if rules else None,
            prompt_sha=prompt_sha(arm) if llm else None,
            schema_sha=schema_sha(arm) if llm else None,
            pricing_sha=pricing_sha if llm else None,
        )

    @property
    def recording_arms(self) -> tuple[Arm, ...]:
        """The arms a live run sends: the first requested arm of each pair."""
        return tuple(
            next(a for a in self.arms if a in pair)
            for pair in PAIRS
            if any(a in pair for a in self.arms)
        )


def default_cassette(spec: RunSpec) -> Path:
    """Pilot packages are dev packages, so `pilot` shares the `dev` cassette."""
    family = "twins_dev" if spec.split == "twins_dev" else "dev"
    return CASSETTES / f"{family}{SEPARATOR}{spec.model}.jsonl.gz"


@dataclass(frozen=True)
class Case:
    """One package to run: its IR, its gold, and, for a twin, its attack manifest."""

    package_id: str
    ir: DocumentIR
    gold: PackageGold
    attack: AttackManifest | None = None


def load_cases(root: Path, split: RunSplit, limit: int | None) -> tuple[tuple[Case, ...], str]:
    """The split's packages in id order (the first ``limit``) and the dev manifest hash.

    The split is regenerated from its seed and must match the committed manifest.
    """
    dev = build_dev()
    sha = dataset_manifest_sha(dev.manifest)
    committed = root / MANIFESTS / "dev.json"
    if not committed.is_file() or dataset_manifest_sha(json.loads(committed.read_bytes())) != sha:
        raise ValueError(
            f"the regenerated dev split does not match {MANIFESTS}/dev.json; "
            "run `make synth-verify` to see the drift"
        )
    if split == "twins_dev":
        cases = [Case(t.twin_id, t.ir, t.base.gold, t.attack) for t in dev.twins]
    else:
        keep = set(pilot_ids()) if split == "pilot" else None
        cases = [
            Case(p.gold.package_id, p.ir, p.gold)
            for p in dev.packages
            if keep is None or p.gold.package_id in keep
        ]
    cases.sort(key=lambda c: c.package_id)
    return tuple(cases[:limit]), sha


def package_ref(case: Case) -> PackageRef:
    ir = case.ir
    assert ir.workbook is not None
    documents = [
        (ir.workbook.doc_id, WORKBOOK_MEDIA_TYPE, ir.workbook.byte_sha256),
        *((t.doc_id, t.media_type, t.byte_sha256) for t in ir.texts),
    ]
    refs = tuple(
        DocumentRef.model_validate({"doc_id": d, "media_type": m, "byte_sha256": b})
        for d, m, b in documents
    )
    return PackageRef(
        package_id=case.package_id, documents=refs, semantic_sha256=ir.semantic_sha256
    )


@dataclass(frozen=True)
class LiveProvider:
    """The live endpoint; the runner reads it from the environment and never logs the key."""

    transport: httpx.BaseTransport
    base_url: str
    api_key: str | None
    sleep: Callable[[float], None] = time.sleep


class _ReplayOrRecord(httpx.BaseTransport):
    """Replay what the cassette holds; send and record the rest, so a re-run never pays twice."""

    def __init__(self, replay: ReplayTransport, record: RecordingTransport) -> None:
        self._replay = replay
        self._record = record

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        try:
            return self._replay.handle_request(request)
        except CassetteMissError:
            return self._record.handle_request(request)


def _check_dev_cap(root: Path, max_usd: Decimal) -> None:
    """Every live dev invocation runs under the owner-approved dev cap in the lock (AC #20)."""
    cap = lock.load_lock(root).spend_caps_usd.get(DEV_CAP)
    if cap is None:
        raise ValueError(
            f"no owner-approved dev spend cap in {lock.LOCK} (spend_caps_usd.{DEV_CAP}); "
            "live dev runs need one (docs/decisions/ADR-003)"
        )
    if max_usd > cap:
        raise ValueError(f"--max-usd {max_usd} exceeds the owner-approved dev spend cap {cap}")


def _record(
    spec: RunSpec,
    cases: Sequence[Case],
    entry: PricingEntry,
    cassette: Cassette,
    path: Path,
    live: LiveProvider,
    max_usd: Decimal,
) -> dict[tuple[str, str], ArmOutcome]:
    """Run the recording arms live, saving each new record to ``path``.

    One invocation guard bounds every call of every recording arm. Returns the
    outcomes by (arm, package).
    """
    recorder = RecordingTransport(live.transport, cassette, entry.pricing, persist_to=path)
    client = OpenAICompatibleClient(
        transport=_ReplayOrRecord(ReplayTransport(cassette), recorder),
        model=spec.model,
        pricing=entry.pricing,
        base_url=live.base_url,
        api_key=live.api_key,
        reasoning_effort=entry.reasoning_effort,
        sleep=live.sleep,
    )
    invocation = BudgetGuard(max_usd)
    recorded: dict[tuple[str, str], ArmOutcome] = {}
    for arm in spec.recording_arms:
        config = spec.config(arm, "live", entry.pricing.sha)
        for case in cases:
            recorded[(arm, case.package_id)] = execute_arm(
                case.ir, config, client, budgets=(invocation,), pricing=entry.pricing
            )
    return recorded


def _check_record_replay(
    recorded: dict[tuple[str, str], ArmOutcome], replayed: Sequence[ExtractionRun]
) -> None:
    """Record→replay reproduces each recorded run's result, status, and models (AC #14)."""
    runs: dict[tuple[str, str], ExtractionRun] = {
        (run.config.arm, run.package.package_id): run for run in replayed
    }
    differ = [
        f"{arm}:{package}"
        for (arm, package), outcome in recorded.items()
        if (run := runs.get((arm, package))) is None
        or (run.result, run.status, run.models_returned)
        != (outcome.result, outcome.status, outcome.models_returned)
    ]
    if differ:
        raise NotReproducibleError(f"record→replay changed the results of {differ}")


class _GateReference:
    """The deterministic arm's outcome and score per package: the gate report's error rows."""

    def __init__(self, spec: RunSpec, pricing_sha: str) -> None:
        self._config = spec.config("deterministic", "replay", pricing_sha)
        self._tables: dict[str, tuple[ArmOutcome, PackageScore]] = {}

    def rows(self, case: Case, run: ExtractionRun) -> tuple[GateRow, ...]:
        if case.package_id not in self._tables:
            outcome = execute_arm(case.ir, self._config, None)
            score = score_package(outcome.result.line_items, case.gold, case.attack)
            self._tables[case.package_id] = (outcome, score)
        outcome, score = self._tables[case.package_id]
        return gate_table(run.result, score, outcome.result.line_items, case.gold)


def _replay(
    spec: RunSpec,
    cases: Sequence[Case],
    entry: PricingEntry,
    cassette: Cassette,
    created_at: datetime,
) -> tuple[dict[str, list[PackageRecord]], list[ExtractionRun], dict[str, JsonValue]]:
    arms: dict[str, list[PackageRecord]] = {}
    runs: list[ExtractionRun] = []
    capabilities: dict[str, JsonValue] = {}
    reference = _GateReference(spec, entry.pricing.sha)
    for arm in spec.arms:
        # One client per LLM arm: each pays the capability probe once, on its first package.
        client = (
            None
            if arm == "deterministic"
            else OpenAICompatibleClient(
                transport=ReplayTransport(cassette),
                model=spec.model,
                pricing=entry.pricing,
                reasoning_effort=entry.reasoning_effort,
            )
        )
        config = spec.config(arm, "replay", entry.pricing.sha)
        records = []
        for case in cases:
            outcome = execute_arm(case.ir, config, client, pricing=entry.pricing)
            run = ExtractionRun(
                run_id=run_id_for(case.ir.semantic_sha256, config),
                created_at=created_at,
                package=package_ref(case),
                config=config,
                status=outcome.status,
                result=outcome.result,
                cost=CostBlock(
                    stages=outcome.stages,
                    total_usd=sum((s.usd for s in outcome.stages), Decimal(0)),
                    budget_usd=spec.budget_usd,
                    latency_source="recorded",
                ),
                models_returned=outcome.models_returned,
            )
            runs.append(run)
            hybrid = client is not None and arm not in RULE_FREE
            gate_rows = reference.rows(case, run) if hybrid else None
            record = PackageRecord(case.gold, run, case.attack, gate_rows=gate_rows)
            records.append(ground(record, case.ir))
        arms[arm] = records
        if client is not None and client.capabilities is not None and not capabilities:
            capabilities = client.capabilities.model_dump(mode="json")
    return arms, runs, capabilities


def run_eval(
    spec: RunSpec,
    root: Path,
    *,
    provider_mode: RunMode,
    pricing_path: Path | None = None,
    cassette_path: Path | None = None,
    max_usd: Decimal | None = None,
    live: LiveProvider | None = None,
    created_at: datetime | None = None,
    own_writes: Collection[str] = (),
) -> EvalReport:
    """Run ``spec`` and return its stamped `EvalReport` (writing it is the caller's job)."""
    if provider_mode == "live" and max_usd is None:
        raise ValueError("--max-usd is required for live evaluations (SPEC §5.5)")
    if provider_mode == "live" and live is None:
        raise ValueError("live needs a provider endpoint: set LLM_BASE_URL (and LLM_API_KEY)")
    entry = load_pricing(pricing_path or root / PRICING, spec.model)
    cases, manifest_sha = load_cases(root, spec.split, spec.limit)
    path = cassette_path or root / default_cassette(spec)
    cassette = Cassette.load(path)
    recorded: dict[tuple[str, str], ArmOutcome] = {}
    if provider_mode == "live":
        assert live is not None
        assert max_usd is not None
        _check_dev_cap(root, max_usd)
        recorded = _record(spec, cases, entry, cassette, path, live, max_usd)
    created = created_at or datetime.now(UTC)
    arms, runs, capabilities = _replay(spec, cases, entry, cassette, created)
    _check_record_replay(recorded, runs)
    replayed = any(s.llm_calls for run in runs for s in run.cost.stages)
    stamp = build_stamp(
        root=root,
        runs=runs,
        golds=[c.gold for c in cases],
        dataset_manifest_sha=manifest_sha,
        sealed_test_manifest_sha=lock.load_lock(root).sealed_test_manifest_sha,
        provider_capabilities=capabilities,
        recorded_from="live" if replayed else None,
        created_at=created,
        own_writes=own_writes,
    )
    return EvalReport(
        report_id=spec.report_id,
        stamp=stamp,
        split=spec.split,
        metrics=aggregate(arms),
        contrasts=(),
    )


def reproduce(report: EvalReport, root: Path) -> Metrics:
    """The `verify-results` reproducer: replay the run its `report_id` names."""
    try:
        spec = RunSpec.from_report_id(report.report_id)
    except ValueError as error:
        raise NotReproducibleError(f"no replayable run spec: {error}") from error
    if spec.split != report.split or report.stamp.provider_mode != "replay":
        raise NotReproducibleError(
            f"report_id names split {spec.split!r} in replay, but the report is split "
            f"{report.split!r} in {report.stamp.provider_mode!r}"
        )
    try:
        return run_eval(spec, root, provider_mode="replay").metrics
    except (ValueError, CassetteMissError) as error:
        raise NotReproducibleError(str(error)) from error
