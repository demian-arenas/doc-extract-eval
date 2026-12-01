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

The sealed splits (`test`, `twins_test`, `test_redraw`) run only under a frozen
pre-registration lock whose hashes match the code (ADR-003): every sealed run,
including a `verify-results` reproduction, is refused on any mismatch. A
tracked sealed run and every live sealed recording append to the sealed access
log; a reproduction never does. Sealed reports also carry each package's outcome
table, from which `python -m evals analyze` computes H1-H5.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Collection, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from functools import cache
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
    cassette_key,
    run_id_for,
)
from doc_extract_eval.extraction.deterministic import rules_sha
from doc_extract_eval.extraction.gate import gate_config_sha
from doc_extract_eval.extraction.pipeline import (
    CHUNKED_ARMS,
    JEV_ARMS,
    RULE_FREE,
    ArmOutcome,
    execute_arm,
)
from doc_extract_eval.extraction.render import Framing, HiddenRendering, prompt_sha, schema_sha
from doc_extract_eval.llm.budget import BudgetGuard
from doc_extract_eval.llm.cassette import (
    Cassette,
    CassetteMissError,
    RecordingTransport,
    ReplayTransport,
    request_meta_with_endpoint,
)
from doc_extract_eval.llm.openai_compatible import OpenAICompatibleClient
from doc_extract_eval.llm.systemone import HttpSystemOneClient
from evals.schemas import EvalReport, Metrics, Split
from evals.scoring import SCORER_VERSION
from evals.scoring.aggregate import GateRow, PackageRecord, aggregate, gate_table, ground
from evals.scoring.score import PackageScore, score_package
from evals.synth import cli as synth_cli
from evals.synth.gold import AttackManifest, PackageGold
from evals.synth.sealed import (
    TEST_V2_MANIFEST,
    SealedPlan,
    SealedSplit,
    build_sealed,
    build_test_v2,
)
from evals.synth.splits import MANIFESTS, build_dev, dataset_manifest_sha, manifest_bytes, pilot_ids

from . import lock
from .pricing import PRICING, PricingEntry, load_pricing
from .results import NotReproducibleError, ResultWriter
from .stamp import build_stamp

RunSplit = Literal["dev", "pilot", "twins_dev", "test", "twins_test", "test_redraw", "test_v2"]
SEALED_RUN_SPLITS: tuple[RunSplit, ...] = ("test", "twins_test", "test_redraw")
V2_SEALED_SPLITS: tuple[RunSplit, ...] = ("test_v2",)
RunMode = Literal["replay", "live"]
Subset = Literal["repeats"]  # the fixed k = 3 nondeterminism subset of `test` (ADR-003)
ARMS: tuple[Arm, ...] = (
    "deterministic",
    "llm_only",
    "llm_only_verified",
    "hybrid",
    "hybrid_verified",
)
EXPLORATORY_ARMS: tuple[Arm, ...] = (
    "hybrid_chunked",
    "hybrid_chunked_verified",
    "hybrid_jev",
    "hybrid_jev_verified",
)
ALL_ARMS: tuple[Arm, ...] = (*ARMS, *EXPLORATORY_ARMS)
DEFAULT_SYSTEMONE_MODEL = "jev-1.14"
# A verified arm replays its sibling's requests; live runs record the first arm of each pair.
PAIRS: tuple[tuple[Arm, ...], ...] = (
    ("llm_only", "llm_only_verified"),
    ("hybrid", "hybrid_verified"),
    ("hybrid_chunked", "hybrid_chunked_verified"),
    ("hybrid_jev", "hybrid_jev_verified"),
)
DEFAULT_RUN_BUDGET_USD = Decimal("0.25")  # the per-run default, as the service's MAX_USD_PER_RUN
CASSETTES = Path("evals/cassettes/synthetic")
DEFAULT_REASON = "confirmatory"  # the sealed access log's reason unless --reason says otherwise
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
    subset: Subset | None = None
    systemone_model: str | None = None
    exploratory: bool = False

    def __post_init__(self) -> None:
        if self.split not in get_args(RunSplit):
            raise ValueError(f"run supports splits {list(get_args(RunSplit))}, not {self.split!r}")
        unknown = sorted(set(self.arms) - set(ALL_ARMS))
        if not self.arms or unknown:
            raise ValueError(f"run supports arms {list(ALL_ARMS)}; got {unknown or 'none'}")
        object.__setattr__(self, "arms", tuple(a for a in ALL_ARMS if a in self.arms))
        if not MODEL_ID.match(self.model) or SEPARATOR in self.model:
            raise ValueError(f"model ID {self.model!r} must match {MODEL_ID.pattern} without '__'")
        if self.uses_jev:
            s1 = self.systemone_model or DEFAULT_SYSTEMONE_MODEL
            if not MODEL_ID.match(s1) or SEPARATOR in s1:
                raise ValueError(
                    f"systemone_model {s1!r} must match {MODEL_ID.pattern} without '__'"
                )
            object.__setattr__(self, "systemone_model", s1)
            if self.split not in V2_SEALED_SPLITS:
                object.__setattr__(self, "exploratory", True)
        elif self.systemone_model is not None:
            raise ValueError("systemone_model is valid only with hybrid_jev / hybrid_jev_verified")
        if self.uses_chunked and self.split not in V2_SEALED_SPLITS:
            object.__setattr__(self, "exploratory", True)
        if self.framing not in get_args(Framing) or self.hidden not in get_args(HiddenRendering):
            raise ValueError(f"unknown framing {self.framing!r} or hidden {self.hidden!r}")
        if self.repeat < 0 or (self.limit is not None and self.limit < 1):
            raise ValueError("repeat must be >= 0 and limit >= 1")
        if not self.budget_usd.is_finite() or self.budget_usd < 0:
            raise ValueError(f"budget_usd must be a non-negative amount, not {self.budget_usd}")
        if self.subset is not None and (
            self.subset not in get_args(Subset) or self.split != "test"
        ):
            raise ValueError(
                f"subset {self.subset!r} needs split 'test' (known: {get_args(Subset)})"
            )

    @property
    def uses_jev(self) -> bool:
        return any(a in JEV_ARMS for a in self.arms)

    @property
    def uses_chunked(self) -> bool:
        return any(a in CHUNKED_ARMS for a in self.arms)

    @property
    def sealed(self) -> bool:
        return self.split in SEALED_RUN_SPLITS or self.split in V2_SEALED_SPLITS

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
        if self.subset is not None:
            parts.append(self.subset)
        if self.systemone_model is not None:
            parts.append(f"s1-{self.systemone_model}")
        if self.exploratory:
            parts.append("exploratory")
        return SEPARATOR.join(parts)

    @classmethod
    def from_report_id(cls, report_id: str) -> RunSpec:
        parts = report_id.split(SEPARATOR)
        if len(parts) < 6 or len(parts) > 10:
            raise ValueError(f"report_id {report_id!r} is not a run report_id")
        split, arms, model, rendering, repeat, budget, *rest = parts
        framing, _, hidden = rendering.partition("-")
        exploratory = False
        if rest and rest[-1] == "exploratory":
            rest.pop()
            exploratory = True
        systemone_model: str | None = None
        if rest and rest[-1].startswith("s1-"):
            systemone_model = rest.pop().removeprefix("s1-")
        subset = rest.pop() if rest and rest[-1] in get_args(Subset) else None
        if len(rest) > 1:
            raise ValueError(f"report_id {report_id!r} has unexpected trailing tokens {rest!r}")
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
                subset=cast(Subset | None, subset),
                systemone_model=systemone_model,
                exploratory=exploratory,
            )
        except InvalidOperation as error:
            raise ValueError(f"report_id {report_id!r} has no valid budget") from error
        if spec.report_id != report_id:
            raise ValueError(f"report_id {report_id!r} is not canonical ({spec.report_id!r})")
        return spec

    def config(
        self, arm: Arm, mode: RunMode, pricing_sha: str, systemone_pricing_sha: str | None = None
    ) -> RunConfig:
        """``arm``'s config; the deterministic arm runs offline, with no model or prompt."""
        llm = arm != "deterministic"
        rules = arm not in RULE_FREE
        effective_pricing = pricing_sha
        if arm in JEV_ARMS and systemone_pricing_sha is not None:
            effective_pricing = canonical_sha256(
                {"llm": pricing_sha, "systemone": systemone_pricing_sha}
            )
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
            pricing_sha=effective_pricing if llm else None,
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
    """One cassette per split family and model.

    Pilot packages are dev packages, so `pilot` shares the `dev` cassette; the
    `repeats` subset holds `test` packages, so it shares the `test` cassette, where
    each repeat's records are keyed apart by their `repeat_index`. Exploratory Jev
    runs store their System-1 + System-2 exchanges in a separate self-contained
    cassette so frozen v1 cassettes remain byte-identical.
    """
    family = "dev" if spec.split == "pilot" else spec.split
    if spec.systemone_model is not None:
        return (
            CASSETTES
            / f"{family}{SEPARATOR}{spec.model}{SEPARATOR}s1-{spec.systemone_model}.jsonl.gz"
        )
    if spec.uses_chunked:
        return CASSETTES / f"{family}{SEPARATOR}{spec.model}{SEPARATOR}chunked.jsonl.gz"
    return CASSETTES / f"{family}{SEPARATOR}{spec.model}.jsonl.gz"


@dataclass(frozen=True)
class Case:
    """One package to run: its IR, its gold, and, for a twin, its attack manifest."""

    package_id: str
    ir: DocumentIR
    gold: PackageGold
    attack: AttackManifest | None = None


def sealed_plan(root: Path) -> SealedPlan:
    """The lock's sealed split plan (seeds, held-out dialects, N_final, redraw size)."""
    if not lock.load_lock(root).sealed:
        raise ValueError(f"the lock is not sealed; sealed splits need {lock.LOCK} sealed first")
    plan, _ = synth_cli.sealed_plan(root, None)
    return plan


@cache
def _build_sealed(plan: SealedPlan) -> SealedSplit:
    return build_sealed(plan)


@cache
def _build_test_v2() -> SealedSplit:
    return build_test_v2()


def _test_v2_cases(root: Path) -> tuple[list[Case], str]:
    """The v2 confirmatory split (`test_v2`, dialects I-L; ADR-005), verified on load."""
    split = _build_test_v2()
    sha = dataset_manifest_sha(split.manifest)
    committed = root / TEST_V2_MANIFEST
    if not committed.is_file() or committed.read_bytes() != manifest_bytes(split.manifest):
        raise ValueError(
            f"the regenerated test_v2 split does not match {TEST_V2_MANIFEST}; "
            "run `python -m evals synth verify --split test_v2` to see the drift"
        )
    return [Case(p.gold.package_id, p.ir, p.gold) for p in split.packages], sha


def _sealed_cases(root: Path, split: RunSplit) -> tuple[list[Case], str]:
    """The sealed split regenerated from the lock's plan, verified against the commitment."""
    sealed = _build_sealed(sealed_plan(root))
    sha = dataset_manifest_sha(sealed.manifest)
    committed = root / lock.TEST_MANIFEST
    expected = lock.load_lock(root).sealed_test_manifest_sha
    if (
        not committed.is_file()
        or committed.read_bytes() != manifest_bytes(sealed.manifest)
        or sha != expected
    ):
        raise ValueError(
            f"the regenerated sealed split does not match {lock.TEST_MANIFEST} and the sealed "
            f"hash {expected}; run `make synth-verify` to see the drift"
        )
    if split == "twins_test":
        return [Case(t.twin_id, t.ir, t.base.gold, t.attack) for t in sealed.twins], sha
    return [
        Case(p.gold.package_id, p.ir, p.gold) for p in sealed.packages if p.gold.split == split
    ], sha


def repeat_subset(cases: Sequence[Case], packages: int) -> list[Case]:
    """The fixed k = 3 subset: the first ``packages / dialects`` package IDs of each dialect."""
    dialects = sorted({c.gold.dialect for c in cases})
    if not dialects or packages % len(dialects):
        raise ValueError(f"{packages} repeat packages do not split evenly over {dialects}")
    per_dialect = packages // len(dialects)
    chosen = [
        case
        for dialect in dialects
        for case in sorted(
            (c for c in cases if c.gold.dialect == dialect), key=lambda c: c.package_id
        )[:per_dialect]
    ]
    if len(chosen) != packages:
        raise ValueError(f"the repeat subset needs {per_dialect} packages in each of {dialects}")
    return chosen


@dataclass(frozen=True)
class CaseSet:
    """The packages one run covers, the split's manifest hash, and the whole split's size."""

    cases: tuple[Case, ...]
    manifest_sha: str
    split_packages: int


def load_split(
    root: Path, split: RunSplit, limit: int | None = None, subset: Subset | None = None
) -> CaseSet:
    """The split's packages in id order (the repeat subset, then the first ``limit``).

    Every split is regenerated from its seed and must match its committed manifest.
    """
    if split in SEALED_RUN_SPLITS:
        cases, sha = _sealed_cases(root, split)
    elif split in V2_SEALED_SPLITS:
        cases, sha = _test_v2_cases(root)
    else:
        dev = build_dev()
        sha = dataset_manifest_sha(dev.manifest)
        committed = root / MANIFESTS / "dev.json"
        if (
            not committed.is_file()
            or dataset_manifest_sha(json.loads(committed.read_bytes())) != sha
        ):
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
    total = len(cases)
    if subset == "repeats":
        cases = repeat_subset(cases, lock.load_lock(root).repeats.packages)
    return CaseSet(tuple(cases[:limit]), sha, total)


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
    """Replay what the cassette holds; copy read-only seed hits; send and record the rest."""

    def __init__(
        self,
        replay: ReplayTransport,
        record: RecordingTransport,
        *,
        seed: Cassette | None = None,
    ) -> None:
        self._replay = replay
        self._record = record
        self._seed = seed

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        try:
            return self._replay.handle_request(request)
        except CassetteMissError:
            if self._seed is not None:
                body, repeat_index, _, endpoint = request_meta_with_endpoint(request)
                key = cassette_key(body, repeat_index, endpoint=endpoint)
                seeded = self._seed.get(key)
                if seeded is not None:
                    if self._record.cassette.add(seeded) and self._record.persist_to:
                        self._record.cassette.save(self._record.persist_to)
                    return self._replay.handle_request(request)
            return self._record.handle_request(request)


def _lineup(values: dict[str, str | None]) -> str:
    """The stamp's lineup hash over every arm (`stamp._per_arm`), deterministic arm included."""
    return canonical_sha256({"lineup": dict(sorted(values.items()))})


def code_hashes(dataset_manifest_sha: str) -> lock.SealedRunHashes:
    """The hashes a sealed run is checked against: what `lock freeze` records.

    `prompt_sha` and `schema_sha` are the five-arm lineup hashes, the values a
    full-lineup report's stamp carries, so one frozen value covers every arm.
    """
    return lock.SealedRunHashes(
        dataset_manifest_sha=dataset_manifest_sha,
        rules_sha=rules_sha(),
        gate_config_sha=gate_config_sha(),
        prompt_sha=_lineup({a: None if a == "deterministic" else prompt_sha(a) for a in ARMS}),
        schema_sha=_lineup({a: None if a == "deterministic" else schema_sha(a) for a in ARMS}),
        scorer_version=SCORER_VERSION,
    )


@dataclass(frozen=True)
class SealedAccess:
    """Where and why a sealed run is logged: a tracked writer and the access reason."""

    writer: ResultWriter
    reason: str = DEFAULT_REASON


def _access_details(spec: RunSpec, mode: RunMode) -> dict[str, JsonValue]:
    return {
        "report_id": spec.report_id,
        "arms": list(spec.arms),
        "model": spec.model,
        "provider_mode": mode,
        "subset": spec.subset,
        "repeat": spec.repeat,
        "framing": spec.framing,
        "hidden": spec.hidden,
        "limit": spec.limit,
    }


def _check_sealed(
    spec: RunSpec,
    root: Path,
    loaded: CaseSet,
    mode: RunMode,
    access: SealedAccess | None,
    *,
    reproducing: bool,
) -> None:
    """Refuse a sealed run that differs from the lock; log it when ``access`` is given."""
    prereg = lock.load_lock(root)
    hashes = code_hashes(loaded.manifest_sha)
    split = cast(Split, spec.split)
    lock.check_sealed_run(
        prereg,
        split=split,
        hashes=hashes,
        n_packages=loaded.split_packages,
        allow_amended=reproducing,
    )
    if access is not None:
        lock.authorize_sealed_run(
            prereg,
            split=split,
            hashes=hashes,
            reason=access.reason,
            writer=access.writer,
            n_packages=loaded.split_packages,
            details=_access_details(spec, mode),
        )


class _BorrowedTransport(httpx.BaseTransport):
    """Forward requests to a shared transport without closing it when a worker client closes."""

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self._inner = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return self._inner.handle_request(request)


def _record(
    spec: RunSpec,
    cases: Sequence[Case],
    entry: PricingEntry,
    cassette: Cassette,
    path: Path,
    live: LiveProvider,
    max_usd: Decimal,
    workers: int = 1,
    *,
    systemone_entry: PricingEntry | None = None,
    systemone_live: LiveProvider | None = None,
    seed_cassette: Cassette | None = None,
) -> dict[tuple[str, str], ArmOutcome]:
    """Run the recording arms live, saving each new record to ``path``.

    One invocation guard bounds every call of every recording arm. Returns the
    outcomes by (arm, package). When ``workers > 1``, the first package warms
    the capability probe serially and the rest execute concurrently.
    """
    recorder = RecordingTransport(live.transport, cassette, entry.pricing, persist_to=path)
    transport = _ReplayOrRecord(ReplayTransport(cassette), recorder, seed=seed_cassette)
    invocation = BudgetGuard(max_usd)

    s1_transport: httpx.BaseTransport | None = None
    if systemone_entry is not None and systemone_live is not None:
        s1_recorder = RecordingTransport(
            systemone_live.transport,
            cassette,
            systemone_entry.pricing,
            usage_dialect="systemone",
            persist_to=path,
        )
        s1_transport = _ReplayOrRecord(ReplayTransport(cassette), s1_recorder)

    def make_client() -> OpenAICompatibleClient:
        return OpenAICompatibleClient(
            transport=_BorrowedTransport(transport),
            model=spec.model,
            pricing=entry.pricing,
            base_url=live.base_url,
            api_key=live.api_key,
            reasoning_effort=entry.reasoning_effort,
            reasoning_format=entry.reasoning_format,
            provider_model=entry.provider_model,
            sleep=live.sleep,
        )

    def make_systemone() -> HttpSystemOneClient | None:
        if systemone_entry is None or systemone_live is None or s1_transport is None:
            return None
        return HttpSystemOneClient(
            transport=_BorrowedTransport(s1_transport),
            model=systemone_entry.pricing.model,
            pricing=systemone_entry.pricing,
            base_url=systemone_live.base_url,
            api_key=systemone_live.api_key,
            provider_model=systemone_entry.provider_model,
            sleep=systemone_live.sleep,
        )

    s1_sha = None if systemone_entry is None else systemone_entry.pricing.sha
    recorded: dict[tuple[str, str], ArmOutcome] = {}
    if workers <= 1 or len(cases) <= 1:
        client = make_client()
        s1_client = make_systemone()
        try:
            for arm in spec.recording_arms:
                config = spec.config(arm, "live", entry.pricing.sha, s1_sha)
                for case in cases:
                    recorded[(arm, case.package_id)] = execute_arm(
                        case.ir,
                        config,
                        client,
                        systemone=s1_client,
                        budgets=(invocation,),
                        pricing=entry.pricing,
                    )
        finally:
            client.close()
            if s1_client is not None:
                s1_client.close()
        return recorded

    def run_case(arm: Arm, config: RunConfig, case: Case) -> tuple[str, str, ArmOutcome]:
        worker_client = make_client()
        worker_s1 = make_systemone()
        try:
            outcome = execute_arm(
                case.ir,
                config,
                worker_client,
                systemone=worker_s1,
                budgets=(invocation,),
                pricing=entry.pricing,
            )
            return arm, case.package_id, outcome
        finally:
            worker_client.close()
            if worker_s1 is not None:
                worker_s1.close()

    # Warm only the 1-request capability probe serially so worker threads replay it
    # instead of blocking behind a potentially 200-row first package (e.g. Dialect E).
    if spec.recording_arms:
        probe_client = make_client()
        try:
            probe_client._ensure_probe((invocation,))
        finally:
            probe_client.close()
    work = [
        (arm, spec.config(arm, "live", entry.pricing.sha, s1_sha), case)
        for arm in spec.recording_arms
        for case in cases
    ]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(run_case, arm, config, case) for arm, config, case in work]
        for fut in futures:
            a_id, p_id, outcome = fut.result()
            recorded[(a_id, p_id)] = outcome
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
    *,
    systemone_entry: PricingEntry | None = None,
) -> tuple[dict[str, list[PackageRecord]], list[ExtractionRun], dict[str, JsonValue]]:
    arms: dict[str, list[PackageRecord]] = {}
    runs: list[ExtractionRun] = []
    capabilities: dict[str, JsonValue] = {}
    reference = _GateReference(spec, entry.pricing.sha)
    s1_sha = None if systemone_entry is None else systemone_entry.pricing.sha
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
                reasoning_format=entry.reasoning_format,
                provider_model=entry.provider_model,
            )
        )
        s1_client = (
            HttpSystemOneClient(
                transport=ReplayTransport(cassette),
                model=systemone_entry.pricing.model,
                pricing=systemone_entry.pricing,
                provider_model=systemone_entry.provider_model,
            )
            if arm in JEV_ARMS and systemone_entry is not None
            else None
        )
        config = spec.config(arm, "replay", entry.pricing.sha, s1_sha)
        records = []
        for case in cases:
            outcome = execute_arm(
                case.ir, config, client, systemone=s1_client, pricing=entry.pricing
            )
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
        if client is not None:
            client.close()
        if s1_client is not None:
            s1_client.close()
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
    systemone_live: LiveProvider | None = None,
    created_at: datetime | None = None,
    own_writes: Collection[str] = (),
    access: SealedAccess | None = None,
    reproducing: bool = False,
    workers: int = 1,
) -> EvalReport:
    """Run ``spec`` and return its stamped `EvalReport` (writing it is the caller's job).

    A sealed split is checked against the frozen lock first; ``access`` logs the
    run in the sealed access log (before any live call), and ``reproducing``
    marks a read-only `verify-results` re-run, which also accepts pre-amendment
    values of the lock. Exploratory v2 arms (ADR-004) never alter the v1 lock
    or confirmatory summary; they still verify the sealed manifest hash and
    spend cap.
    """
    if provider_mode == "live" and max_usd is None:
        raise ValueError("--max-usd is required for live evaluations (SPEC §5.5)")
    if provider_mode == "live" and live is None:
        raise ValueError("live needs a provider endpoint: set LLM_BASE_URL (and LLM_API_KEY)")
    if provider_mode == "live" and spec.uses_jev and systemone_live is None:
        raise ValueError(
            "live hybrid_jev runs need SYSTEMONE_API_KEY (or OPENROUTER_API_KEY) in the environment"
        )
    if provider_mode == "live":
        assert max_usd is not None
        bucket: Literal["dev", "sealed"] = (
            "sealed" if (spec.sealed or spec.split in V2_SEALED_SPLITS) else "dev"
        )
        lock.check_spend_cap(lock.load_lock(root), bucket, max_usd)
    prices = pricing_path or root / PRICING
    entry = load_pricing(prices, spec.model)
    s1_entry = (
        load_pricing(prices, spec.systemone_model)
        if spec.uses_jev and spec.systemone_model is not None
        else None
    )
    loaded = load_split(root, spec.split, spec.limit, spec.subset)
    cases, manifest_sha = loaded.cases, loaded.manifest_sha
    if spec.split in V2_SEALED_SPLITS:
        v2_problems = lock.check_v2_lock(root)
        if v2_problems:
            raise lock.SealedRunRefused("; ".join(v2_problems))
        if access is not None:
            arm_prompts: dict[str, str | None] = {
                a: None if a == "deterministic" else prompt_sha(a) for a in spec.arms
            }
            arm_schemas: dict[str, str | None] = {
                a: None if a == "deterministic" else schema_sha(a) for a in spec.arms
            }
            lock.log_v2_sealed_access(
                root,
                dataset_manifest_sha=manifest_sha,
                hashes={
                    "rules_sha": rules_sha(),
                    "gate_config_sha": gate_config_sha(),
                    "prompt_sha": _lineup(arm_prompts),
                    "schema_sha": _lineup(arm_schemas),
                    "scorer_version": SCORER_VERSION,
                },
                reason=access.reason,
                writer=access.writer,
                details={
                    **_access_details(spec, provider_mode),
                    "systemone_model": spec.systemone_model,
                },
            )
    elif spec.sealed and not spec.exploratory:
        _check_sealed(spec, root, loaded, provider_mode, access, reproducing=reproducing)
    elif spec.sealed and spec.exploratory and access is not None:
        exp_prompts: dict[str, str | None] = {
            a: None if a == "deterministic" else prompt_sha(a) for a in spec.arms
        }
        exp_schemas: dict[str, str | None] = {
            a: None if a == "deterministic" else schema_sha(a) for a in spec.arms
        }
        lock.log_exploratory_sealed_access(
            lock.load_lock(root),
            split=cast(Split, spec.split),
            dataset_manifest_sha=manifest_sha,
            hashes={
                "rules_sha": rules_sha(),
                "gate_config_sha": gate_config_sha(),
                "prompt_sha": _lineup(exp_prompts),
                "schema_sha": _lineup(exp_schemas),
                "scorer_version": SCORER_VERSION,
            },
            reason=access.reason,
            writer=access.writer,
            details={
                **_access_details(spec, provider_mode),
                "systemone_model": spec.systemone_model,
            },
        )
    elif access is not None and not spec.sealed:
        raise ValueError(f"only sealed splits are access-logged, not {spec.split!r}")
    path = cassette_path or root / default_cassette(spec)
    cassette = Cassette.load(path)
    recorded: dict[tuple[str, str], ArmOutcome] = {}
    if provider_mode == "live":
        assert live is not None
        assert max_usd is not None
        seed: Cassette | None = None
        if spec.uses_jev or spec.uses_chunked:
            family = "dev" if spec.split == "pilot" else spec.split
            v1_path = root / CASSETTES / f"{family}{SEPARATOR}{spec.model}.jsonl.gz"
            if v1_path.is_file() and v1_path != path:
                seed = Cassette.load(v1_path)
        recorded = _record(
            spec,
            cases,
            entry,
            cassette,
            path,
            live,
            max_usd,
            workers=workers,
            systemone_entry=s1_entry,
            systemone_live=systemone_live,
            seed_cassette=seed,
        )
    created = created_at or datetime.now(UTC)
    arms, runs, capabilities = _replay(
        spec, cases, entry, cassette, created, systemone_entry=s1_entry
    )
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
        metrics=aggregate(arms, tables=spec.sealed or spec.split in V2_SEALED_SPLITS),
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
        return run_eval(spec, root, provider_mode="replay", reproducing=True).metrics
    except (ValueError, CassetteMissError) as error:  # SealedRunRefused is a ValueError
        raise NotReproducibleError(str(error)) from error
