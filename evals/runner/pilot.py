"""`python -m evals pilot`: recalibration acceptance and power from a pilot `EvalReport` (ADR-003).

The pilot is accepted when it covers the whole `pilot` split, `llm_only` F1 is in
[0.80, 0.97], and `OTHER_WRONG_VALUE` is at most 20% of wrong-value outcomes.
N_final comes from the sample SD of per-package `llm_only` F1 (ADR-003
"Power-sized N"), together with the power of H1's non-inferiority test.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Context, Decimal
from fractions import Fraction
from pathlib import Path

from pydantic import JsonValue

from doc_extract_eval.domain.canonical import canonical_json, canonical_sha256
from evals.schemas import ArmMetrics, EvalReport
from evals.stats.protocol import REPORT_QUANTUM, n_final, n_required, noninferiority_power
from evals.synth.splits import pilot_ids

PILOT_ARM = "llm_only"
PILOT_LOG = Path("evals/results/pilot_log.jsonl")  # every evaluated pilot, accepted or not
# The stamp fields that identify what a logged pilot ran: data, prompts, scorer, model, spend.
LOGGED_STAMP = (
    "git_commit",
    "git_dirty",
    "dataset_manifest_sha",
    "prompt_sha",
    "schema_sha",
    "scorer_version",
    "provider_mode",
    "recorded_from",
    "model_requested",
    "models_returned",
    "pricing_sha",
    "cost_usd",
    "n_llm_calls",
)
F1_MIN = Decimal("0.80")
F1_MAX = Decimal("0.97")
OTHER_WRONG_VALUE_SHARE_MAX = Decimal("0.20")

_CTX = Context(prec=60, rounding=ROUND_HALF_UP)


def sample_sd(values: Sequence[Decimal]) -> Decimal:
    """The sample standard deviation (n - 1 denominator), exact up to the final square root."""
    if len(values) < 2:
        raise ValueError("the pilot SD needs at least two packages")
    exact = [Fraction(v) for v in values]
    mean = sum(exact, Fraction(0)) / len(exact)
    variance = sum(((v - mean) ** 2 for v in exact), Fraction(0)) / (len(exact) - 1)
    quotient = _CTX.divide(Decimal(variance.numerator), Decimal(variance.denominator))
    return _CTX.sqrt(quotient)


@dataclass(frozen=True)
class PilotSummary:
    packages: int
    complete: bool  # every pilot package was run
    f1: Decimal
    other_wrong_value_share: Decimal
    sd_llm_pilot: Decimal
    n_required: int
    n_final: int
    noninferiority_power: Decimal

    @property
    def f1_accepted(self) -> bool:
        return F1_MIN <= self.f1 <= F1_MAX

    @property
    def other_wrong_value_accepted(self) -> bool:
        return self.other_wrong_value_share <= OTHER_WRONG_VALUE_SHARE_MAX

    @property
    def accepted(self) -> bool:
        return self.complete and self.f1_accepted and self.other_wrong_value_accepted

    def as_json(self) -> dict[str, JsonValue]:
        return {
            "packages": self.packages,
            "complete": self.complete,
            "f1": f"{self.f1:f}",
            "f1_range": [f"{F1_MIN:f}", f"{F1_MAX:f}"],
            "f1_accepted": self.f1_accepted,
            "other_wrong_value_share": f"{self.other_wrong_value_share:f}",
            "other_wrong_value_share_max": f"{OTHER_WRONG_VALUE_SHARE_MAX:f}",
            "other_wrong_value_accepted": self.other_wrong_value_accepted,
            "sd_llm_pilot": f"{self.sd_llm_pilot.quantize(REPORT_QUANTUM):f}",
            "n_required": self.n_required,
            "n_final": self.n_final,
            "noninferiority_power": f"{self.noninferiority_power:f}",
            "accepted": self.accepted,
        }


def _text(block: dict[str, JsonValue], *path: str) -> str:
    value: JsonValue = block
    for key in path:
        if not isinstance(value, dict) or key not in value:
            raise ValueError(f"pilot: the {PILOT_ARM} metrics have no {'.'.join(path)}")
        value = value[key]
    if not isinstance(value, str):
        raise ValueError(f"pilot: {'.'.join(path)} must be a decimal string")
    return value


def summarize(arm: ArmMetrics, expected_packages: int) -> PilotSummary:
    per_package = arm.f1.get("per_package")
    if not isinstance(per_package, dict) or not per_package:
        raise ValueError(f"pilot: the {PILOT_ARM} metrics have no per_package F1")
    values = [Decimal(_text(per_package, name)) for name in sorted(per_package)]
    sd = sample_sd(values)
    n = n_final(sd)
    return PilotSummary(
        packages=len(values),
        complete=len(values) == expected_packages,
        f1=Decimal(_text(arm.f1, "overall", "f1")),
        other_wrong_value_share=Decimal(_text(arm.outcome_codes, "other_wrong_value_share")),
        sd_llm_pilot=sd,
        n_required=n_required(sd),
        n_final=n,
        noninferiority_power=noninferiority_power(n, sd),
    )


def pilot_summary(report: EvalReport) -> PilotSummary:
    if report.split != "pilot":
        raise ValueError(f"pilot needs an EvalReport of split 'pilot', not {report.split!r}")
    arm = report.metrics.arms.get(PILOT_ARM)
    if arm is None:
        raise ValueError(f"pilot needs the {PILOT_ARM} arm in the report")
    return summarize(arm, len(pilot_ids()))


def log_pilot(
    root: Path, report: EvalReport, summary: PilotSummary, now: datetime | None = None
) -> Path:
    """Append one pilot evaluation to the pilot log (ADR-003: every pilot is logged)."""
    stamp = report.stamp.model_dump(mode="json")
    entry: dict[str, JsonValue] = {
        "logged_at": (now or datetime.now(UTC)).isoformat(),
        "report_id": report.report_id,
        "metrics_sha256": canonical_sha256(report.metrics),
        "stamp": {name: stamp[name] for name in LOGGED_STAMP},
        "summary": summary.as_json(),
    }
    path = root / PILOT_LOG
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as handle:
        handle.write(canonical_json(entry) + b"\n")
    return path
