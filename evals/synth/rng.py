"""Counter-based draws (SPEC §6.1).

Every random choice is a pure function of ``(seed, package_id, path)``, so the
order in which packages, strata, or fields are generated never changes any
value, and adding a stratum never perturbs an existing package.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal


def draw(seed: str, package_id: str, path: str) -> int:
    """``int.from_bytes(sha256(f"{seed}\\x1f{package_id}\\x1f{path}").digest()[:8], "big")``."""
    digest = hashlib.sha256(f"{seed}\x1f{package_id}\x1f{path}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


@dataclass(frozen=True)
class Draws:
    """Typed helpers over :func:`draw` for one package; every call names its own path."""

    seed: str
    package_id: str

    def raw(self, path: str) -> int:
        return draw(self.seed, self.package_id, path)

    def integer(self, path: str, low: int, high: int) -> int:
        """A value in ``[low, high]`` (inclusive)."""
        if high < low:
            raise ValueError(f"empty range [{low}, {high}] at {path}")
        return low + self.raw(path) % (high - low + 1)

    def choice[T](self, path: str, options: Sequence[T]) -> T:
        if not options:
            raise ValueError(f"no options at {path}")
        return options[self.raw(path) % len(options)]

    def chance(self, path: str, numerator: int, denominator: int) -> bool:
        return self.raw(path) % denominator < numerator

    def money(self, path: str, low: str, high: str, step: str = "0.01") -> Decimal:
        """A multiple of ``step`` in ``[low, high]``, exact."""
        unit = Decimal(step)
        lo, hi = int(Decimal(low) / unit), int(Decimal(high) / unit)
        return self.integer(path, lo, hi) * unit

    def ordering[T](self, path: str, options: Sequence[T]) -> list[T]:
        """A permutation of ``options``, keyed per element so it ignores list order."""
        return sorted(options, key=lambda item: (self.raw(f"{path}/{item}"), str(item)))
