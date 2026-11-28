"""`evals/pricing.toml`: the only price source for evaluation (SPEC §6.6).

Each table is keyed by a public model ID and holds `Decimal` strings
(`input_per_1m`, `cached_input_per_1m`, `output_per_1m`, USD per 1M tokens), an
optional `reasoning_effort`, and the `source` and `verified_on` of the prices.
`Pricing.sha` hashes an entry with `domain.pricing_sha`, as the service does.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from doc_extract_eval.llm.budget import Pricing
from doc_extract_eval.llm.client import PricingRequiredError

PRICING = Path("evals/pricing.toml")
PRICE_KEYS = ("input_per_1m", "cached_input_per_1m", "output_per_1m")
REQUIRED_TEXT = ("source", "verified_on")


@dataclass(frozen=True)
class PricingEntry:
    pricing: Pricing
    reasoning_effort: str | None
    source: str
    verified_on: str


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
    unknown = sorted(set(entry) - {*PRICE_KEYS, *REQUIRED_TEXT, "reasoning_effort"})
    missing = sorted({*PRICE_KEYS, *REQUIRED_TEXT} - set(entry))
    if unknown or missing:
        raise ValueError(f"pricing for {model!r}: unknown keys {unknown}, missing keys {missing}")
    effort = entry.get("reasoning_effort")
    texts = [entry[k] for k in REQUIRED_TEXT]
    if not all(isinstance(t, str) for t in texts) or not isinstance(effort, str | None):
        raise ValueError(f"pricing for {model!r}: source, verified_on, reasoning_effort are text")
    prices = [_price(model, key, entry[key]) for key in PRICE_KEYS]
    return PricingEntry(
        pricing=Pricing(model, *prices),
        reasoning_effort=effort,
        source=entry["source"],
        verified_on=str(entry["verified_on"]),
    )
