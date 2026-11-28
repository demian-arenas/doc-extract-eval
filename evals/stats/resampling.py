"""Paired package-cluster bootstrap and paired permutation tests (ADR-003 statistical protocol).

Every draw comes from a counter-based SHA-256 stream, so results never depend on a
library's RNG stream, and every statistic is computed in exact rational
arithmetic, so identical inputs give byte-identical outputs on every platform.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from fractions import Fraction
from functools import cache
from math import ceil, lcm
from typing import Any, Literal

import numpy as np
import numpy.typing as npt

SEED = 20261127
B = 2000
EXACT_MAX_N = 20
M = 100_000
CI_LEVEL = Fraction(95, 100)

Number = int | Decimal | Fraction
Alternative = Literal["greater", "less"]
IntArray = npt.NDArray[np.int64]
_INT64_SAFE = 2**62


def _digest(seed: int, *parts: object) -> bytes:
    return hashlib.sha256("\x1f".join(map(str, (seed, *parts))).encode()).digest()


def uniform_index(n: int, seed: int, *parts: object) -> int:
    """An unbiased integer in [0, n), by rejection on 64-bit draws."""
    limit = 2**64 - 2**64 % n
    attempt = 0
    while True:
        value = int.from_bytes(_digest(seed, *parts, attempt)[:8], "big")
        if value < limit:
            return value % n
        attempt += 1


@cache
def resample_counts(n: int, b: int = B, seed: int = SEED) -> IntArray:
    """``counts[r, i]``: how often package ``i`` is drawn in resample ``r`` (with replacement)."""
    counts = np.zeros((b, n), dtype=np.int64)
    for r in range(b):
        for j in range(n):
            counts[r, uniform_index(n, seed, "bootstrap", n, r, j)] += 1
    counts.setflags(write=False)
    return counts


@cache
def flip_masks(n: int, m: int = M, seed: int = SEED) -> npt.NDArray[np.bool_]:
    """``masks[k, i]``: whether Monte Carlo draw ``k`` swaps package ``i``'s arm labels."""
    blocks = ceil(n / 256)
    raw = b"".join(_digest(seed, "flip", n, k, block) for k in range(m) for block in range(blocks))
    bits = np.unpackbits(np.frombuffer(raw, dtype=np.uint8)).reshape(m, blocks * 256)
    masks = bits[:, :n].astype(bool)
    masks.setflags(write=False)
    return masks


def as_fraction(value: Number) -> Fraction:
    return value if isinstance(value, Fraction) else Fraction(value)


def _scaled(values: Sequence[Number]) -> tuple[list[int], int]:
    """Integer numerators over one common denominator."""
    fractions = [as_fraction(v) for v in values]
    denominator = lcm(*(f.denominator for f in fractions)) if fractions else 1
    return [int(f * denominator) for f in fractions], denominator


def _weighted_sums(weights: npt.NDArray[Any], values: list[int]) -> npt.NDArray[np.object_]:
    """Exact ``weights @ values`` (int64 when no overflow is possible, Python ints otherwise)."""
    bound = max((abs(v) for v in values), default=0) * int(weights.max(initial=0)) * len(values)
    if bound < _INT64_SAFE:
        return (weights.astype(np.int64) @ np.array(values, dtype=np.int64)).astype(object)
    return np.asarray(weights.astype(object) @ np.array(values, dtype=object), dtype=object)


def percentile_ci(
    statistics: Sequence[Fraction], level: Fraction = CI_LEVEL
) -> tuple[Fraction, Fraction]:
    """Nearest-rank percentile interval.

    Returns order statistics ⌈a/2·B⌉ and ⌈(1 - a/2)·B⌉ (1-based), where a = 1 - level.
    """
    ordered = sorted(statistics)
    tail = (1 - level) / 2
    lo = ceil(tail * len(ordered))
    hi = ceil((1 - tail) * len(ordered))
    return ordered[max(lo, 1) - 1], ordered[hi - 1]


def bootstrap_ci(
    columns: Mapping[str, Sequence[Number]],
    statistic: Callable[[Mapping[str, Fraction]], Fraction],
    *,
    b: int = B,
    seed: int = SEED,
) -> tuple[Fraction, Fraction]:
    """Paired cluster bootstrap CI of ``statistic`` over per-package column sums.

    Every column is resampled with the same package draws, so arms stay paired.
    ``statistic`` receives the resampled sum of each column.
    """
    sizes = {len(v) for v in columns.values()}
    if len(sizes) != 1 or 0 in sizes:
        raise ValueError("bootstrap needs non-empty columns of one common length")
    counts = resample_counts(sizes.pop(), b, seed)
    sums: dict[str, npt.NDArray[np.object_]] = {}
    scale: dict[str, int] = {}
    for name, values in columns.items():
        numerators, scale[name] = _scaled(values)
        sums[name] = _weighted_sums(counts, numerators)
    stats = [
        statistic({name: Fraction(int(sums[name][r]), scale[name]) for name in columns})
        for r in range(b)
    ]
    return percentile_ci(stats)


def _all_subset_sums(values: list[int]) -> npt.NDArray[np.object_]:
    sums = np.zeros(1, dtype=object)
    for v in values:
        sums = np.concatenate([sums, sums + v])
    return sums


def _flip_sums(
    columns: Sequence[list[int]], seed: int
) -> tuple[list[npt.NDArray[np.object_]], int, bool]:
    """Subset sums per column over every flip (N ≤ 20) or over M Monte Carlo flips."""
    n = len(columns[0])
    if n <= EXACT_MAX_N:
        return [_all_subset_sums(c) for c in columns], 2**n, True
    masks = flip_masks(n, M, seed)
    return [_weighted_sums(masks, c) for c in columns], M, False


def _p_value(extreme: int, draws: int, exact: bool) -> Fraction:
    return Fraction(extreme, draws) if exact else Fraction(1 + extreme, 1 + draws)


def sign_flip_p(d: Sequence[Number], alternative: Alternative, *, seed: int = SEED) -> Fraction:
    """One-sided paired sign-flip test on T = Σ d_i (equivalently mean d_i).

    A flip negates d_i, so T* = T - 2·Σ_{flipped} d_i. ``greater`` counts T* ≥ T
    (Σ_flipped ≤ 0); ``less`` counts T* ≤ T (Σ_flipped ≥ 0).
    """
    if not d:
        raise ValueError("a permutation test needs at least one package")
    numerators, _ = _scaled(d)
    (sums,), draws, exact = _flip_sums([numerators], seed)
    extreme = sums <= 0 if alternative == "greater" else sums >= 0
    return _p_value(int(np.count_nonzero(extreme)), draws, exact)


def pooled_superiority_p(
    a: Sequence[tuple[int, int]],
    b: Sequence[tuple[int, int]],
    alternative: Alternative,
    *,
    seed: int = SEED,
) -> Fraction:
    """One-sided paired label-swap test on T = Σnum_A/Σden_A - Σnum_B/Σden_B.

    ``a`` and ``b`` hold each package's (numerator, denominator) counts, such as
    (TP, TP + FP) for precision or (successes, payloads) for ASR. A flip swaps one
    package's A and B vectors. A ratio with a zero denominator counts as 0.
    """
    if len(a) != len(b) or not a:
        raise ValueError("a permutation test needs paired, non-empty arms")
    a_num, a_den = sum(x for x, _ in a), sum(y for _, y in a)
    b_num, b_den = sum(x for x, _ in b), sum(y for _, y in b)
    observed = _ratio(a_num, a_den) - _ratio(b_num, b_den)
    dn = [bn - an for (an, _), (bn, _) in zip(a, b, strict=True)]
    dd = [bd - ad for (_, ad), (_, bd) in zip(a, b, strict=True)]
    (sn, sd), draws, exact = _flip_sums([dn, dd], seed)
    na, da = a_num + sn, a_den + sd
    nb, db = b_num - sn, b_den - sd
    da_zero, db_zero = da == 0, db == 0
    na, da = np.where(da_zero, 0, na), np.where(da_zero, 1, da)
    nb, db = np.where(db_zero, 0, nb), np.where(db_zero, 1, db)
    # T* compared with T = P/Q exactly: (na·db - nb·da)·Q vs P·da·db, with da, db > 0.
    left = (na * db - nb * da) * observed.denominator
    right = da * db * observed.numerator
    extreme = left >= right if alternative == "greater" else left <= right
    return _p_value(int(np.count_nonzero(extreme)), draws, exact)


def _ratio(numerator: int, denominator: int) -> Fraction:
    return Fraction(0) if denominator == 0 else Fraction(numerator, denominator)


def auroc_cluster(
    packages: Sequence[Sequence[tuple[Decimal, bool]]], *, b: int = B, seed: int = SEED
) -> tuple[Fraction | None, tuple[Fraction, Fraction] | None]:
    """AUROC of a score against binary labels, with a package-cluster bootstrap CI.

    Each package holds its rows' (score, is_positive). AUROC = P(score_pos > score_neg)
    + ½·P(tie) over all positive-negative pairs, across packages. A resample
    reweights whole packages, so the pair counts become a quadratic form in the
    package weights. Returns (None, None) when either class is empty.
    """
    n = len(packages)
    pos = [[s for s, y in p if y] for p in packages]
    neg = [[s for s, y in p if not y] for p in packages]
    if not n or not any(pos) or not any(neg):
        return None, None
    # twice the concordance between package i's positives and package j's negatives
    pairs = [
        [sum(2 * (sp > sn) + (sp == sn) for sp in pos[i] for sn in neg[j]) for j in range(n)]
        for i in range(n)
    ]
    # Σ w_i = n bounds every quadratic form w·C·w by max(C)·n², and w·P by rows·n.
    biggest = max(max(row) for row in pairs) + sum(map(len, pos)) + sum(map(len, neg))
    dtype: type = np.int64 if biggest * n * n < _INT64_SAFE else object
    c: npt.NDArray[Any] = np.array(pairs, dtype=dtype)
    p_count: npt.NDArray[Any] = np.array([len(x) for x in pos], dtype=dtype)
    n_count: npt.NDArray[Any] = np.array([len(x) for x in neg], dtype=dtype)

    def auc(w: npt.NDArray[np.int64]) -> Fraction | None:
        w = w.astype(dtype)
        denominator = 2 * int(w @ p_count) * int(w @ n_count)
        return None if denominator == 0 else Fraction(int(w @ c @ w), denominator)

    point = auc(np.ones(n, dtype=np.int64))
    counts = resample_counts(n, b, seed)
    stats = [s for s in (auc(counts[r]) for r in range(b)) if s is not None]
    return point, percentile_ci(stats) if stats else None
