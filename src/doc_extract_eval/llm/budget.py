"""Pricing, usage-based cost, and the hard budget guard (SPEC §5.5).

Prices are USD per one million tokens, held as exact `Decimal`. Cost comes from
provider-reported `usage` only; the budget guard bounds every call by its worst
case before anything reaches the transport.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from decimal import Decimal

from doc_extract_eval.domain.canonical import pricing_sha
from doc_extract_eval.domain.models import Usage

PER_TOKEN = Decimal(1_000_000)


@dataclass(frozen=True)
class Pricing:
    """One model's prices, USD per 1M tokens."""

    model: str
    input_per_1m: Decimal
    cached_input_per_1m: Decimal
    output_per_1m: Decimal

    def __post_init__(self) -> None:
        prices = (self.input_per_1m, self.cached_input_per_1m, self.output_per_1m)
        if any(not isinstance(p, Decimal) or not p.is_finite() or p < 0 for p in prices):
            raise ValueError("prices must be finite non-negative Decimals")

    @property
    def sha(self) -> str:
        return pricing_sha(
            self.model, self.input_per_1m, self.cached_input_per_1m, self.output_per_1m
        )


def worst_case_usd(prompt_bytes: int, max_output_tokens: int, pricing: Pricing) -> Decimal:
    """⌈prompt UTF-8 bytes / 2⌉ × input + max_output_tokens × output."""
    prompt_tokens = -(-prompt_bytes // 2)
    return (
        Decimal(prompt_tokens) * pricing.input_per_1m
        + Decimal(max_output_tokens) * pricing.output_per_1m
    ) / PER_TOKEN


def cost_usd(usage: Usage, pricing: Pricing) -> Decimal:
    """(prompt - cached) × input + cached × cached-input + completion × output."""
    cached = min(usage.cached_prompt_tokens, usage.prompt_tokens)
    return (
        Decimal(usage.prompt_tokens - cached) * pricing.input_per_1m
        + Decimal(cached) * pricing.cached_input_per_1m
        + Decimal(usage.completion_tokens) * pricing.output_per_1m
    ) / PER_TOKEN


@dataclass
class BudgetGuard:
    """A spend limit. A call is admitted only if spent + in-flight + its worst case fits."""

    limit_usd: Decimal
    spent_usd: Decimal = field(default=Decimal(0))
    _reserved_usd: Decimal = field(default=Decimal(0), init=False, repr=False, compare=False)
    _lock: threading.Lock = field(
        default_factory=threading.Lock, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if not self.limit_usd.is_finite() or self.limit_usd < 0:
            raise ValueError("a budget is a finite non-negative Decimal")

    def admits(self, worst_case: Decimal) -> bool:
        with self._lock:
            return self.spent_usd + self._reserved_usd + worst_case <= self.limit_usd

    def try_reserve(self, worst_case: Decimal) -> bool:
        with self._lock:
            if self.spent_usd + self._reserved_usd + worst_case > self.limit_usd:
                return False
            self._reserved_usd += worst_case
            return True

    def settle(self, worst_case: Decimal, actual: Decimal) -> None:
        with self._lock:
            self._reserved_usd = max(self._reserved_usd - worst_case, Decimal(0))
            self.spent_usd += actual

    def charge(self, usd: Decimal) -> None:
        with self._lock:
            self.spent_usd += usd

    @property
    def remaining_usd(self) -> Decimal:
        with self._lock:
            return max(self.limit_usd - self.spent_usd - self._reserved_usd, Decimal(0))
