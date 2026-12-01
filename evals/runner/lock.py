"""The pre-registration lock (ADR-003): seal, freeze, amend, sealed-run gate, and checks.

`evals/preregistration.lock.json` fixes the thesis, H1-H5, the protocol constants,
and the sealed split plan before the system under test exists. Its lifecycle:

1. committed with ``sealed_test_manifest_sha: "TBD"``;
2. `seal` writes the test manifest hash and N_final once, before any scanner or rule code;
3. `freeze` records the frozen hashes before the first sealed run;
4. `amend` changes a frozen value only with a written reason, kept forever.

`check` validates the file, ties its protocol section to the constants the code
runs with, and enforces the ordering invariant: no commit adding files under
the guarded paths may come before (or be) the commit that first seals the hash.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, JsonValue, ValidationError, model_validator

from doc_extract_eval.domain.models import Dec, DomainModel, NonNegDec, Sha256Hex
from evals.schemas import BootstrapParams, Split
from evals.scoring import SCORER_VERSION
from evals.stats import protocol, resampling, tcc
from evals.synth.gold import HELD_OUT_DIALECTS
from evals.synth.splits import MANIFESTS, dataset_manifest_sha

from . import git
from .results import RESULTS, ResultWriter

LOCK = Path("evals/preregistration.lock.json")
ADR = Path("docs/decisions/ADR-003-preregistration-and-statistical-protocol.md")
TEST_MANIFEST = MANIFESTS / "test.json"
ACCESS_LOG = RESULTS / "sealed_access_log.jsonl"
GUARDED = ("src/doc_extract_eval/ingestion", "src/doc_extract_eval/extraction/deterministic")
SEALED_SPLITS: tuple[Split, ...] = ("test", "twins_test", "test_redraw")
HYPOTHESIS_IDS = ("H1", "H2", "H3", "H4", "H5")
ADR_LINE = "sealed_test_manifest_sha: "
ADR_PENDING = f"{ADR_LINE}TBD (committed before any Phase 2 scanner code)"

FrozenField = Literal[
    "rules_sha", "gate_config_sha", "prompt_sha", "schema_sha", "scorer_version", "n_final"
]
PosInt = Annotated[int, Field(ge=1)]


class LockError(ValueError):
    """A lock operation that the protocol forbids."""


class SealedRunRefused(LockError):
    """A sealed evaluation whose configuration differs from the lock."""


# --- Model ---------------------------------------------------------------------------------------


class Hypothesis(DomainModel):
    id: Literal["H1", "H2", "H3", "H4", "H5"]
    title: str
    split: Split
    claim: str
    components: tuple[str, ...]  # the contrast ids that decide it
    decision: str


class Permutation(DomainModel):
    exact_max_n: PosInt
    monte_carlo_draws: PosInt
    seed: int


class Power(DomainModel):
    delta: Dec
    z_975: Dec
    z_90: Dec
    sd_det_s1: Dec
    det_inflation: Dec
    n_min: PosInt
    n_multiple: PosInt
    n_required_at_zero_pilot_sd: PosInt
    n_final_at_zero_pilot_sd: PosInt


class Tcc(DomainModel):
    c_review_usd: tuple[Dec, ...]
    c_error_usd: tuple[Dec, ...]


class Protocol(DomainModel):
    alpha: Dec
    delta_f1: Dec
    delta_external: Dec
    cost_ratio_max: Dec
    false_abstention_max: Dec
    defended_asr_max: Dec
    undefended_asr_min: Dec
    min_downgrades: PosInt
    confirmatory_family: tuple[str, ...]
    ci_level: Dec
    bootstrap: BootstrapParams
    permutation: Permutation
    power: Power
    tcc: Tcc


class SplitPlan(DomainModel):
    seed: str
    dialects: tuple[str, ...]
    packages: PosInt | None  # None: N_final, recorded by `seal` from the test manifest
    twins_of: Split | None


class Repeats(DomainModel):
    k: PosInt
    packages: PosInt
    arms: tuple[str, ...]


class Frozen(DomainModel):
    rules_sha: Sha256Hex
    gate_config_sha: Sha256Hex
    prompt_sha: Sha256Hex
    schema_sha: Sha256Hex
    scorer_version: str
    n_final: PosInt
    frozen_at: datetime

    @model_validator(mode="after")
    def _n_final_rule(self) -> Self:
        if self.n_final < protocol.N_MIN or self.n_final % protocol.N_MULTIPLE:
            raise ValueError(
                f"n_final must be >= {protocol.N_MIN} and a multiple of {protocol.N_MULTIPLE}"
            )
        return self


class Amendment(DomainModel):
    amended_at: datetime
    field: FrozenField
    old: str
    new: str
    reason: Annotated[str, Field(min_length=1)]


class PreregistrationLock(DomainModel):
    schema_version: Literal[1]
    thesis: str
    primary_metric: str
    hypotheses: tuple[Hypothesis, ...]
    protocol: Protocol
    sealed_splits: dict[Split, SplitPlan]
    repeats: Repeats
    spend_caps_usd: dict[str, NonNegDec]
    sealed_test_manifest_sha: Sha256Hex | Literal["TBD"]
    frozen: Frozen | None
    amendments: tuple[Amendment, ...]

    @model_validator(mode="after")
    def _shape(self) -> Self:
        if tuple(h.id for h in self.hypotheses) != HYPOTHESIS_IDS:
            raise ValueError(f"hypotheses must be exactly {HYPOTHESIS_IDS} in order")
        if tuple(self.sealed_splits) != SEALED_SPLITS:
            raise ValueError(f"sealed_splits must be exactly {SEALED_SPLITS} in order")
        if self.frozen is not None and self.sealed_test_manifest_sha == "TBD":
            raise ValueError("a lock cannot be frozen before it is sealed")
        if self.amendments and self.frozen is None:
            raise ValueError("amendments apply to frozen values only")
        return self

    @property
    def sealed(self) -> bool:
        return self.sealed_test_manifest_sha != "TBD"


def _dec(value: Fraction | Decimal | int) -> Decimal:
    if isinstance(value, Fraction):
        return Decimal(value.numerator) / Decimal(value.denominator)
    return Decimal(value)


def expected_protocol() -> Protocol:
    """The protocol section as the code runs it; the committed lock must equal it."""
    return Protocol(
        alpha=_dec(protocol.ALPHA),
        delta_f1=_dec(protocol.DELTA_F1),
        delta_external=_dec(protocol.DELTA_EXTERNAL),
        cost_ratio_max=_dec(protocol.COST_RATIO_MAX),
        false_abstention_max=_dec(protocol.FALSE_ABSTENTION_MAX),
        defended_asr_max=_dec(protocol.DEFENDED_ASR_MAX),
        undefended_asr_min=_dec(protocol.UNDEFENDED_ASR_MIN),
        min_downgrades=protocol.MIN_DOWNGRADES,
        confirmatory_family=protocol.CONFIRMATORY,
        ci_level=_dec(resampling.CI_LEVEL),
        bootstrap=BootstrapParams(B=resampling.B, seed=resampling.SEED),
        permutation=Permutation(
            exact_max_n=resampling.EXACT_MAX_N,
            monte_carlo_draws=resampling.M,
            seed=resampling.SEED,
        ),
        power=Power(
            delta=protocol.POWER_DELTA,
            z_975=protocol.Z_975,
            z_90=protocol.Z_90,
            sd_det_s1=protocol.SD_DET_S1,
            det_inflation=protocol.DET_INFLATION,
            n_min=protocol.N_MIN,
            n_multiple=protocol.N_MULTIPLE,
            n_required_at_zero_pilot_sd=protocol.n_required(Decimal(0)),
            n_final_at_zero_pilot_sd=protocol.n_final(Decimal(0)),
        ),
        tcc=Tcc(c_review_usd=tcc.C_REVIEW, c_error_usd=tcc.C_ERROR),
    )


# --- Persistence ---------------------------------------------------------------------------------


def lock_bytes(lock: PreregistrationLock) -> bytes:
    data = lock.model_dump(mode="json")
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode()


def load_lock(root: Path) -> PreregistrationLock:
    return PreregistrationLock.model_validate_json((root / LOCK).read_bytes())


def save_lock(root: Path, lock: PreregistrationLock) -> None:
    (root / LOCK).write_bytes(lock_bytes(lock))


def _guarded_present(root: Path) -> list[str]:
    return [p for p in GUARDED if (root / p).exists()]


def manifest_counts(manifest: dict[str, object]) -> dict[str, int]:
    """Packages per sealed split in a test manifest."""
    entries = manifest.get("packages")
    counts = Counter(
        str(e.get("split"))
        for e in (entries if isinstance(entries, list) else [])
        if isinstance(e, dict)
    )
    return {split: counts[split] for split in sorted(counts)}


def _sealed_plans(lock: PreregistrationLock, manifest: dict[str, object]) -> dict[Split, SplitPlan]:
    """The lock's split plans with N_final taken from the manifest, which must match the plan."""
    counts = manifest_counts(manifest)
    n_final = counts.get("test", 0)
    if n_final < protocol.N_MIN or n_final % protocol.N_MULTIPLE:
        raise LockError(
            f"refusing to seal: {TEST_MANIFEST} has {n_final} test packages; N_final must be "
            f">= {protocol.N_MIN} and a multiple of {protocol.N_MULTIPLE}"
        )
    plans = {
        name: plan if plan.packages is not None else plan.model_copy(update={"packages": n_final})
        for name, plan in lock.sealed_splits.items()
    }
    expected = {name: plans[name].packages for name in sorted(plans)}
    if counts != expected:
        raise LockError(f"refusing to seal: {TEST_MANIFEST} holds {counts}, the plan {expected}")
    return plans


# --- Lifecycle -----------------------------------------------------------------------------------


def seal(root: Path) -> str:
    """Write the test manifest hash into the lock and ADR-003, and N_final into the plan, once."""
    lock = load_lock(root)
    if lock.sealed:
        raise LockError(
            f"refusing to seal: sealed_test_manifest_sha is already "
            f"{lock.sealed_test_manifest_sha}; the commitment is never rewritten"
        )
    present = _guarded_present(root)
    if present:
        raise LockError(f"refusing to seal after scanner or rule code exists: {present}")
    manifest = root / TEST_MANIFEST
    if not manifest.exists():
        raise LockError(f"refusing to seal: {TEST_MANIFEST} is missing; generate the test split")
    adr = root / ADR
    text = adr.read_text(encoding="utf-8")
    if ADR_PENDING not in text:
        raise LockError(f"{ADR} has no pending commitment line to replace: {ADR_PENDING!r}")
    data = json.loads(manifest.read_bytes())
    plans = _sealed_plans(lock, data)
    sha = dataset_manifest_sha(data)
    save_lock(
        root, lock.model_copy(update={"sealed_test_manifest_sha": sha, "sealed_splits": plans})
    )
    adr.write_text(text.replace(ADR_PENDING, ADR_LINE + sha), encoding="utf-8")
    return sha


def freeze(
    lock: PreregistrationLock,
    *,
    rules_sha: str,
    gate_config_sha: str,
    prompt_sha: str,
    schema_sha: str,
    n_final: int,
    now: datetime | None = None,
) -> PreregistrationLock:
    """Record the frozen hashes and N_final before the first sealed evaluation."""
    if not lock.sealed:
        raise LockError("refusing to freeze an unsealed lock; run `python -m evals seal` first")
    if lock.frozen is not None:
        raise LockError("the lock is already frozen; change a value with `lock amend --reason`")
    sealed_n = lock.sealed_splits["test"].packages
    if n_final != sealed_n:
        raise LockError(f"n_final {n_final} differs from the {sealed_n} sealed test packages")
    frozen = Frozen(
        rules_sha=rules_sha,
        gate_config_sha=gate_config_sha,
        prompt_sha=prompt_sha,
        schema_sha=schema_sha,
        scorer_version=SCORER_VERSION,
        n_final=n_final,
        frozen_at=now or datetime.now(UTC),
    )
    return lock.model_copy(update={"frozen": frozen})


def amend(
    lock: PreregistrationLock,
    *,
    field: FrozenField,
    value: str,
    reason: str,
    now: datetime | None = None,
) -> PreregistrationLock:
    """Change one frozen value, recording the old value, the new one, and why."""
    if lock.frozen is None:
        raise LockError("nothing to amend: the lock is not frozen")
    if not reason.strip():
        raise LockError("an amendment needs a written --reason")
    old = lock.frozen.model_dump(mode="json")
    frozen = Frozen.model_validate({**old, field: value})
    amendment = Amendment(
        amended_at=now or datetime.now(UTC),
        field=field,
        old=str(old[field]),
        new=str(getattr(frozen, field)),
        reason=reason.strip(),
    )
    return PreregistrationLock.model_validate(
        {
            **lock.model_dump(),
            "frozen": frozen,
            "amendments": (*lock.amendments, amendment),
        }
    )


@dataclass(frozen=True)
class SealedRunHashes:
    """The configuration a sealed evaluation would run with."""

    dataset_manifest_sha: str
    rules_sha: str
    gate_config_sha: str
    prompt_sha: str
    schema_sha: str
    scorer_version: str


CapScope = Literal["dev", "sealed", "external"]
CAP_SCOPES: tuple[CapScope, ...] = ("dev", "sealed", "external")
N_FINAL_SPLITS: tuple[Split, ...] = ("test", "twins_test")  # sized by N_final


def check_sealed_run(
    lock: PreregistrationLock,
    *,
    split: Split,
    hashes: SealedRunHashes,
    n_packages: int | None = None,
    allow_amended: bool = False,
) -> None:
    """Refuse a sealed evaluation unless the lock is frozen and every hash matches it.

    ``n_packages`` is the whole split's size (before any subset or limit); `test`
    and `twins_test` must hold exactly N_final packages. ``allow_amended`` also
    accepts a value that a later amendment replaced: a reproduction of a
    pre-amendment result, which ADR-003 keeps reported beside the amended one.
    """
    if split not in SEALED_SPLITS:
        raise LockError(f"{split} is not a sealed split")
    if lock.frozen is None:
        raise SealedRunRefused(
            f"refusing sealed run on {split}: the lock is not frozen. Fix: run "
            "`python -m evals lock hashes`, then `lock freeze` with those values, and commit "
            f"{LOCK} before any sealed evaluation (ADR-003)"
        )
    frozen = {k: str(v) for k, v in lock.frozen.model_dump(mode="json").items()}
    accepted: dict[str, set[str]] = {
        "dataset_manifest_sha": {lock.sealed_test_manifest_sha},
        **{name: {value} for name, value in frozen.items()},
    }
    if allow_amended:
        for amendment in lock.amendments:
            accepted[amendment.field].add(amendment.old)
    observed: dict[str, str] = dict(asdict(hashes))
    if n_packages is not None and split in N_FINAL_SPLITS:
        observed["n_final"] = str(n_packages)
    mismatches = [
        f"{name}: lock {frozen.get(name, lock.sealed_test_manifest_sha)}, run {value}"
        for name, value in observed.items()
        if value not in accepted[name]
    ]
    if mismatches:
        raise SealedRunRefused(
            f"refusing sealed run on {split}: "
            + "; ".join(mismatches)
            + ". Fix: restore the frozen code, or change a frozen value only through "
            "`python -m evals lock amend --reason` (ADR-003)"
        )


def authorize_sealed_run(
    lock: PreregistrationLock,
    *,
    split: Split,
    hashes: SealedRunHashes,
    reason: str,
    writer: ResultWriter,
    now: datetime | None = None,
    n_packages: int | None = None,
    details: dict[str, JsonValue] | None = None,
) -> dict[str, JsonValue]:
    """Refuse a sealed evaluation on any mismatch with the lock; otherwise log the access.

    ``details`` (arms, model, mode, subset, repeat, rendering, report ID) join
    the entry beside the hashes, so the log says exactly what was looked at.
    """
    if split not in SEALED_SPLITS:
        raise LockError(f"{split} is not a sealed split")
    if writer.scratch:
        raise SealedRunRefused("a sealed evaluation writes tracked results, never scratch")
    if not reason.strip():
        raise SealedRunRefused("a sealed evaluation needs a written reason for the access log")
    check_sealed_run(lock, split=split, hashes=hashes, n_packages=n_packages)
    entry: dict[str, JsonValue] = {
        "accessed_at": (now or datetime.now(UTC)).isoformat(),
        "git_commit": writer.commit,
        "split": split,
        "reason": reason.strip(),
        **(details or {}),
        **asdict(hashes),
    }
    writer.append_jsonl(ACCESS_LOG, entry)
    return entry


def log_exploratory_sealed_access(
    lock: PreregistrationLock,
    *,
    split: Split,
    dataset_manifest_sha: str,
    hashes: Mapping[str, JsonValue],
    reason: str,
    writer: ResultWriter,
    now: datetime | None = None,
    details: dict[str, JsonValue] | None = None,
) -> dict[str, JsonValue]:
    """Record an exploratory evaluation on a sealed split in the access log (ADR-003 §4).

    Exploratory post-freeze arms (ADR-004) do not overwrite the frozen v1 lock,
    but every access to a sealed split must still be auditable in
    ``evals/results/sealed_access_log.jsonl`` with ``exploratory=True``.
    """
    if split not in SEALED_SPLITS:
        raise LockError(f"{split} is not a sealed split")
    if writer.scratch:
        raise SealedRunRefused("a sealed evaluation access log entry needs a clean tracked writer")
    if not reason.strip():
        raise SealedRunRefused("a sealed evaluation needs a written reason for the access log")
    if lock.sealed and dataset_manifest_sha != lock.sealed_test_manifest_sha:
        raise SealedRunRefused(
            f"exploratory sealed run on {split} does not match sealed_test_manifest_sha"
        )
    entry: dict[str, JsonValue] = {
        "accessed_at": (now or datetime.now(UTC)).isoformat(),
        "git_commit": writer.commit,
        "split": split,
        "exploratory": True,
        "reason": reason.strip(),
        "dataset_manifest_sha": dataset_manifest_sha,
        **(details or {}),
        **hashes,
    }
    writer.append_jsonl(ACCESS_LOG, entry)
    return entry


def check_spend_cap(lock: PreregistrationLock, scope: CapScope, max_usd: Decimal) -> None:
    """Every live invocation runs under its owner-approved cap in the lock (ADR-003)."""
    cap = lock.spend_caps_usd.get(scope)
    if cap is None:
        raise ValueError(
            f"no owner-approved {scope} spend cap in {LOCK} (spend_caps_usd.{scope}); live "
            f"{scope} runs need one. Fix: after owner approval, run `python -m evals lock "
            f"set-cap --scope {scope} --usd <amount>` and commit the lock (docs/decisions/ADR-003)"
        )
    if max_usd > cap:
        raise ValueError(f"--max-usd {max_usd} exceeds the owner-approved {scope} spend cap {cap}")


def set_cap(lock: PreregistrationLock, *, scope: CapScope, usd: Decimal) -> PreregistrationLock:
    """Record an owner-approved live spend cap; the lock's history keeps every change."""
    if scope not in CAP_SCOPES:
        raise LockError(f"unknown cap scope {scope!r}; known: {list(CAP_SCOPES)}")
    if not usd.is_finite() or usd < 0:
        raise LockError(f"a spend cap must be a non-negative USD amount, not {usd}")
    caps = {**lock.spend_caps_usd, scope: usd}
    return lock.model_copy(update={"spend_caps_usd": dict(sorted(caps.items()))})


# --- Checks --------------------------------------------------------------------------------------


def _sealed_value(text: str | None) -> object:
    try:
        return json.loads(text or "").get("sealed_test_manifest_sha")
    except (ValueError, AttributeError):
        return None


def seal_commit(root: Path) -> str | None:
    """The first commit on HEAD's history whose lock carries a non-TBD sealed hash."""
    commits = git.git(
        root, "log", "--reverse", "--topo-order", "--format=%H", "--", LOCK.as_posix()
    ).stdout.split()
    for commit in commits:
        value = _sealed_value(git.show(root, commit, LOCK.as_posix()))
        if isinstance(value, str) and value != "TBD":
            return commit
    return None


def history_problems(root: Path, lock: PreregistrationLock) -> list[str]:
    """The AC #19 ordering invariant over HEAD's history and the working tree."""
    if git.is_shallow(root):
        return [
            "shallow clone: the lock check needs full history "
            "(run `git fetch --unshallow`; in CI use actions/checkout with fetch-depth: 0)"
        ]
    problems = []
    if not lock.sealed:
        problems += [
            f"{path}/ exists but the lock is not sealed; seal the test split first"
            for path in _guarded_present(root)
        ]
    adds = git.git(
        root, "log", "--full-history", "--diff-filter=A", "--format=%H", "--", *GUARDED
    ).stdout.split()
    if not adds:
        return problems
    sealed_at = seal_commit(root)
    for commit in adds:
        if sealed_at is None:
            problems.append(f"commit {commit} adds files under {GUARDED} before any seal commit")
        elif commit == sealed_at or not git.is_ancestor(sealed_at, commit, root):
            problems.append(
                f"commit {commit} adds files under {GUARDED} but does not come after "
                f"the seal commit {sealed_at}"
            )
    return problems


def check(root: Path) -> list[str]:
    """Every problem with the lock; empty when it is valid and the ordering holds."""
    try:
        lock = load_lock(root)
    except (ValidationError, ValueError, OSError) as error:
        return [f"{LOCK}: invalid: {str(error).splitlines()[0]}"]
    problems = []
    if lock.protocol != expected_protocol():
        problems.append(
            f"{LOCK}: protocol constants differ from evals/stats; a pre-registered constant "
            "changes only in both places together"
        )
    if any(plan.dialects != HELD_OUT_DIALECTS for plan in lock.sealed_splits.values()):
        problems.append(f"{LOCK}: sealed splits must use the held-out dialects {HELD_OUT_DIALECTS}")
    adr = root / ADR
    if not adr.exists() or f"{ADR_LINE}{lock.sealed_test_manifest_sha}" not in adr.read_text(
        encoding="utf-8"
    ):
        problems.append(
            f"{ADR}: its commitment line must read {ADR_LINE}{lock.sealed_test_manifest_sha}"
        )
    if lock.sealed:
        manifest = root / TEST_MANIFEST
        if not manifest.exists():
            problems.append(f"{TEST_MANIFEST} is missing but the lock is sealed")
        else:
            data = json.loads(manifest.read_bytes())
            if dataset_manifest_sha(data) != lock.sealed_test_manifest_sha:
                problems.append(f"{TEST_MANIFEST} does not hash to the sealed_test_manifest_sha")
            planned = {name: plan.packages for name, plan in sorted(lock.sealed_splits.items())}
            if manifest_counts(data) != planned:
                problems.append(
                    f"{LOCK}: sealed_splits packages {planned} differ from {TEST_MANIFEST}'s "
                    f"{manifest_counts(data)}"
                )
    return problems + history_problems(root, lock) + check_v2_lock(root)


V2_LOCK = Path("evals/preregistration_v2.lock.json")
V2_MANIFEST = Path("data/synthetic/manifests/test_v2.json")
V2_JEV = Path("src/doc_extract_eval/extraction/jev.py")
V2_CASSETTE_GLOB = "evals/cassettes/synthetic/test_v2__*"


def check_v2_lock(root: Path) -> list[str]:
    """Verify `preregistration_v2.lock.json` (`test_v2` manifest, frozen code, and git order)."""
    lock_path = root / V2_LOCK
    manifest_path = root / V2_MANIFEST
    has_v2_results = (root / RESULTS).is_dir() and any((root / RESULTS).glob("test_v2__*.json"))
    if not lock_path.is_file():
        if manifest_path.is_file() or has_v2_results:
            return [f"{V2_LOCK} is missing while test_v2 artifacts exist"]
        return []
    import hashlib

    from doc_extract_eval.domain.canonical import canonical_sha256
    from doc_extract_eval.domain.models import Arm
    from doc_extract_eval.extraction.deterministic import rules_sha
    from doc_extract_eval.extraction.gate import gate_config_sha
    from doc_extract_eval.extraction.render import prompt_sha, schema_sha
    from evals.scoring import SCORER_VERSION

    v1_arms: tuple[Arm, ...] = (
        "deterministic",
        "llm_only",
        "llm_only_verified",
        "hybrid",
        "hybrid_verified",
    )
    prompt_v1 = canonical_sha256(
        {
            "lineup": dict(
                sorted(
                    {a: None if a == "deterministic" else prompt_sha(a) for a in v1_arms}.items()
                )
            )
        }
    )
    schema_v1 = canonical_sha256(
        {
            "lineup": dict(
                sorted(
                    {a: None if a == "deterministic" else schema_sha(a) for a in v1_arms}.items()
                )
            )
        }
    )

    problems: list[str] = []
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return [f"{V2_LOCK}: invalid JSON: {error}"]
    if not manifest_path.is_file():
        problems.append(f"{V2_MANIFEST} is missing but {V2_LOCK} seals it")
    else:
        actual_sha = dataset_manifest_sha(json.loads(manifest_path.read_bytes()))
        if actual_sha != data.get("sealed_test_v2_manifest_sha"):
            problems.append(
                f"{V2_MANIFEST}: dataset_manifest_sha {actual_sha} differs from "
                f"{V2_LOCK} ({data.get('sealed_test_v2_manifest_sha')})"
            )
    frozen = data.get("frozen_code")
    if isinstance(frozen, dict):
        jev_path = root / V2_JEV
        if not jev_path.is_file():
            problems.append(f"{V2_JEV} is missing but {V2_LOCK} freezes it")
        else:
            jev_sha = hashlib.sha256(jev_path.read_bytes()).hexdigest()
            if jev_sha != frozen.get("jev_py_sha256"):
                problems.append(
                    f"{V2_JEV}: SHA-256 {jev_sha} differs from frozen {V2_LOCK} "
                    f"({frozen.get('jev_py_sha256')})"
                )
        for name, actual in (
            ("rules_sha", rules_sha()),
            ("gate_config_sha", gate_config_sha()),
            ("prompt_sha_v1", prompt_v1),
            ("schema_sha_v1", schema_v1),
            ("scorer_version", SCORER_VERSION),
        ):
            if name in frozen and actual != frozen[name]:
                problems.append(f"{V2_LOCK}: frozen {name} {frozen[name]} != current {actual}")
    if (root / ".git").exists() and not git.is_shallow(root):
        lock_commits = git.git(
            root, "log", "--reverse", "--topo-order", "--format=%H", "--", V2_LOCK.as_posix()
        ).stdout.split()
        cassette_adds = git.git(
            root,
            "log",
            "--full-history",
            "--diff-filter=A",
            "--format=%H",
            "--",
            V2_CASSETTE_GLOB,
        ).stdout.split()
        if cassette_adds:
            sealed_at = lock_commits[0] if lock_commits else None
            for commit in cassette_adds:
                if sealed_at is None:
                    problems.append(
                        f"commit {commit} adds {V2_CASSETTE_GLOB} before {V2_LOCK} exists"
                    )
                elif commit == sealed_at or not git.is_ancestor(sealed_at, commit, root):
                    problems.append(
                        f"commit {commit} adds {V2_CASSETTE_GLOB} without coming after "
                        f"the v2 seal commit {sealed_at}"
                    )
    return problems


def log_v2_sealed_access(
    root: Path,
    *,
    dataset_manifest_sha: str,
    hashes: Mapping[str, JsonValue],
    reason: str,
    writer: ResultWriter,
    now: datetime | None = None,
    details: dict[str, JsonValue] | None = None,
) -> dict[str, JsonValue]:
    """Verify the v2 lock and log every live or tracked-replay access to `test_v2`."""
    if writer.scratch:
        raise SealedRunRefused("a sealed test_v2 access log entry needs a clean tracked writer")
    if not reason.strip():
        raise SealedRunRefused("a sealed test_v2 evaluation needs a written reason")
    problems = check_v2_lock(root)
    if problems:
        raise SealedRunRefused("; ".join(problems))
    entry: dict[str, JsonValue] = {
        "accessed_at": (now or datetime.now(UTC)).isoformat(),
        "git_commit": writer.commit,
        "split": "test_v2",
        "reason": reason.strip(),
        "dataset_manifest_sha": dataset_manifest_sha,
        **(details or {}),
        **hashes,
    }
    writer.append_jsonl(ACCESS_LOG, entry)
    return entry
