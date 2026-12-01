"""`evals/pricing.toml`: the only price source for evaluation (SPEC §6.6).

Each table is keyed by a public model ID and holds `Decimal` strings
(`input_per_1m`, `cached_input_per_1m`, `output_per_1m`, USD per 1M tokens), an
optional `reasoning_effort`, and the `source` and `verified_on` of the prices.
`Pricing.sha` hashes an entry with `domain.pricing_sha`, as the service does.

Two optional keys never enter `pricing_sha`. `provider_model` is the ID the
provider's API expects in the request body (an OpenRouter slug such as
`vendor/model`); the table key stays the clean, filename-safe ID that names
runs, reports, and cassettes. `role` assigns the model its ADR-003 lineup slot
(`M1`, `M2`, or `M3`), which the confirmatory analysis reads.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal, cast, get_args

from doc_extract_eval.llm.budget import Pricing
from doc_extract_eval.llm.client import PricingRequiredError

PRICING = Path("evals/pricing.toml")
PRICE_KEYS = ("input_per_1m", "cached_input_per_1m", "output_per_1m")
REQUIRED_TEXT = ("source", "verified_on")
OPTIONAL_TEXT = ("reasoning_effort", "reasoning_format", "provider_model", "role")
Role = Literal["M1", "M2", "M3"]
ReasoningFormat = Literal["openai", "openrouter"]


@dataclass(frozen=True)
class PricingEntry:
    pricing: Pricing
    reasoning_effort: str | None
    source: str
    verified_on: str
    provider_model: str | None = None  # the request body's model; None sends the table key
    role: Role | None = None
    reasoning_format: ReasoningFormat = "openai"

    @property
    def request_model(self) -> str:
        return self.provider_model or self.pricing.model


def _price(model: str, key: str, value: object) -> Decimal:
    # TOML floats are binary; prices must be exact decimal strings.
    if not isinstance(value, str):
        raise ValueError(f"pricing for {model!r}: {key} must be a Decimal string, got {value!r}")
    try:
        return Decimal(value)
    except InvalidOperation as error:
        raise ValueError(f"pricing for {model!r}: {key}={value!r} is not a decimal") from error


def load_pricing(path: Path, model: str) -> PricingEntry:
    """The entry for ``model``; `PricingRequiredError` when there is none."""
    if not path.is_file():
        raise PricingRequiredError(model)
    tables = tomllib.loads(path.read_text(encoding="utf-8"))
    entry = tables.get(model)
    if entry is None:
        raise PricingRequiredError(model)
    if not isinstance(entry, dict):
        raise ValueError(f"pricing for {model!r} must be a table")
    return _entry(model, entry)


def _entry(model: str, entry: dict[str, object]) -> PricingEntry:
    unknown = sorted(set(entry) - {*PRICE_KEYS, *REQUIRED_TEXT, *OPTIONAL_TEXT})
    missing = sorted({*PRICE_KEYS, *REQUIRED_TEXT} - set(entry))
    if unknown or missing:
        raise ValueError(f"pricing for {model!r}: unknown keys {unknown}, missing keys {missing}")
    texts = [entry[k] for k in REQUIRED_TEXT]
    optional = {k: entry.get(k) for k in OPTIONAL_TEXT}
    if not all(isinstance(t, str) for t in texts) or not all(
        isinstance(v, str | None) for v in optional.values()
    ):
        raise ValueError(
            f"pricing for {model!r}: {', '.join((*REQUIRED_TEXT, *OPTIONAL_TEXT))} are text"
        )
    provider_model = cast(str | None, optional["provider_model"])
    if provider_model is not None and not provider_model.strip():
        raise ValueError(f"pricing for {model!r}: provider_model must not be empty")
    role = optional["role"]
    if role is not None and role not in get_args(Role):
        raise ValueError(f"pricing for {model!r}: role must be one of {list(get_args(Role))}")
    rformat = optional["reasoning_format"] or "openai"
    if rformat not in get_args(ReasoningFormat):
        allowed = list(get_args(ReasoningFormat))
        raise ValueError(f"pricing for {model!r}: reasoning_format must be one of {allowed}")
    prices = [_price(model, key, entry[key]) for key in PRICE_KEYS]
    return PricingEntry(
        pricing=Pricing(model, *prices),
        reasoning_effort=cast(str | None, optional["reasoning_effort"]),
        source=cast(str, entry["source"]),
        verified_on=str(entry["verified_on"]),
        provider_model=provider_model,
        role=cast(Role | None, role),
        reasoning_format=cast(ReasoningFormat, rformat),
    )


def load_lineup(path: Path) -> dict[Role, str]:
    """The model ID holding each ADR-003 role (`M1`, `M2`, `M3`); each role at most once."""
    if not path.is_file():
        return {}
    lineup: dict[Role, str] = {}
    for model, table in tomllib.loads(path.read_text(encoding="utf-8")).items():
        if not isinstance(table, dict):
            raise ValueError(f"pricing for {model!r} must be a table")
        role = _entry(model, table).role
        if role is None:
            continue
        if role in lineup:
            raise ValueError(f"role {role} is held by both {lineup[role]!r} and {model!r}")
        lineup[role] = model
    return dict(sorted(lineup.items()))
