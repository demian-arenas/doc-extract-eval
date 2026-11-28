"""Total cost of correctness (ADR-003 business view; sensitivity only, never a claim)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from doc_extract_eval.domain.canonical import decimal_str

from .protocol import to_decimal

C_REVIEW: tuple[Decimal, ...] = (Decimal("0.10"), Decimal("0.50"), Decimal("2.00"))
C_ERROR: tuple[Decimal, ...] = (Decimal(1), Decimal(10), Decimal(100))

BeatsWhen = Literal["ratio_above", "ratio_below", "always", "never"]


@dataclass(frozen=True)
class TccCounts:
    """One arm's totals over a split: LLM USD, abstained fields, and undetected errors."""

    llm_usd: Decimal
    abstentions: int
    undetected_errors: int
    n_packages: int

    def per_100(self) -> tuple[Fraction, Fraction, Fraction]:
        scale = Fraction(100, max(self.n_packages, 1))
        return (
            Fraction(self.llm_usd) * scale,
            self.abstentions * scale,
            self.undetected_errors * scale,
        )


def tcc_grid(counts: TccCounts) -> list[dict[str, str]]:
    """TCC per 100 packages = LLM $ + c_review × abstentions + c_error × undetected errors."""
    usd, abstentions, errors = counts.per_100()
    rows = []
    for c_review in C_REVIEW:
        for c_error in C_ERROR:
            tcc = usd + Fraction(c_review) * abstentions + Fraction(c_error) * errors
            rows.append(
                {
                    "c_review": decimal_str(c_review),
                    "c_error": decimal_str(c_error),
                    "tcc_per_100_packages": f"{to_decimal(tcc):f}",
                }
            )
    return rows


def break_even(a: TccCounts, b: TccCounts) -> list[dict[str, str | None]]:
    """Per c_review: the ratio r = c_error / c_review at which arm ``a`` starts to beat ``b``.

    ``a`` beats ``b`` when Δusd + c_review·Δabstentions + r·c_review·Δerrors < 0 (Δ = a - b).
    """
    usd_a, abst_a, err_a = a.per_100()
    usd_b, abst_b, err_b = b.per_100()
    d_usd, d_abst, d_err = usd_a - usd_b, abst_a - abst_b, err_a - err_b
    rows: list[dict[str, str | None]] = []
    for c_review in C_REVIEW:
        fixed = d_usd + Fraction(c_review) * d_abst
        when: BeatsWhen
        ratio: Fraction | None = None
        if d_err == 0:
            when = "always" if fixed < 0 else "never"
        else:
            ratio = -fixed / (Fraction(c_review) * d_err)
            if d_err < 0:
                when = "always" if ratio < 0 else "ratio_above"
            else:
                when = "never" if ratio <= 0 else "ratio_below"
            if when in ("always", "never"):
                ratio = None
        rows.append(
            {
                "c_review": decimal_str(c_review),
                "break_even_ratio": None if ratio is None else f"{to_decimal(ratio):f}",
                "a_beats_b_when": when,
            }
        )
    return rows
