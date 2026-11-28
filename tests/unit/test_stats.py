"""The ADR-003 statistical protocol: resampling, tests, Holm, verdicts, power, and TCC."""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction
from itertools import product
from statistics import NormalDist

import pytest

from doc_extract_eval.domain.canonical import canonical_json
from evals.stats.protocol import (
    ExternalInput,
    FieldCounts,
    FrontierInput,
    InjectionInput,
    VerifierInput,
    decide,
    evaluate,
    flip_rate,
    holm,
    n_final,
    n_required,
    noninferiority_power,
    normal_cdf,
)
from evals.stats.resampling import (
    SEED,
    B,
    M,
    bootstrap_ci,
    pooled_superiority_p,
    resample_counts,
    sign_flip_p,
)
from evals.stats.tcc import TccCounts, break_even, tcc_grid


def brute_sign_flip(d: list[Fraction], greater: bool) -> Fraction:
    observed = sum(d)
    hits = 0
    for signs in product((1, -1), repeat=len(d)):
        t = sum(s * x for s, x in zip(signs, d, strict=True))
        hits += t >= observed if greater else t <= observed
    return Fraction(hits, 2 ** len(d))


def brute_pooled(a: list[tuple[int, int]], b: list[tuple[int, int]], greater: bool) -> Fraction:
    def stat(x: list[tuple[int, int]], y: list[tuple[int, int]]) -> Fraction:
        def r(v: list[tuple[int, int]]) -> Fraction:
            den = sum(q for _, q in v)
            return Fraction(sum(p for p, _ in v), den) if den else Fraction(0)

        return r(x) - r(y)

    observed = stat(a, b)
    hits = 0
    for swaps in product((False, True), repeat=len(a)):
        x = [bi if s else ai for ai, bi, s in zip(a, b, swaps, strict=True)]
        y = [ai if s else bi for ai, bi, s in zip(a, b, swaps, strict=True)]
        t = stat(x, y)
        hits += t >= observed if greater else t <= observed
    return Fraction(hits, 2 ** len(a))


def test_power_formula_gives_the_pinned_sizes() -> None:
    assert n_required(Decimal(0)) == 65
    assert n_final(Decimal(0)) == 68
    assert n_final(Decimal("0.2")) % 4 == 0
    assert n_final(Decimal("0.2")) > 68
    # ADR-003: "about 0.60 at N = 68"; cross-checked against the stdlib normal CDF.
    assert noninferiority_power(68, Decimal(0)) == Decimal("0.6033")
    for x in ("-2.5", "-0.3", "0", "0.2618", "1.7"):
        expected = NormalDist().cdf(float(x))
        assert abs(float(normal_cdf(Decimal(x))) - expected) < 1e-12


def test_resampling_is_seeded_and_paired() -> None:
    counts = resample_counts(7)
    assert counts.shape == (B, 7)
    assert (counts.sum(axis=1) == 7).all()
    assert (resample_counts(7, B, SEED) == counts).all()
    assert not (resample_counts(7, B, SEED + 1) == counts).all()


def test_bootstrap_ci_is_exact_and_brackets_the_estimate() -> None:
    values = [Fraction(n, 7) for n in range(10)]
    lo, hi = bootstrap_ci({"x": values}, lambda s: s["x"] / 10)
    mean = sum(values) / 10
    assert lo <= mean <= hi
    assert lo < hi
    assert bootstrap_ci({"x": [Decimal("0.5")] * 6}, lambda s: s["x"] / 6) == (
        Fraction(1, 2),
        Fraction(1, 2),
    )


@pytest.mark.parametrize("greater", [True, False])
def test_sign_flip_enumerates_every_flip_including_identity(greater: bool) -> None:
    d = [
        Fraction(3, 10),
        Fraction(-1, 5),
        Fraction(1, 2),
        Fraction(0),
        Fraction(7, 3),
        Fraction(-2),
    ]
    p = sign_flip_p(d, "greater" if greater else "less")
    assert p == brute_sign_flip(d, greater)
    assert p >= Fraction(1, 2 ** len(d))


@pytest.mark.parametrize("greater", [True, False])
def test_pooled_label_swap_matches_brute_force(greater: bool) -> None:
    a = [(9, 10), (7, 9), (0, 0), (5, 8), (6, 6), (3, 7)]
    b = [(8, 11), (7, 10), (1, 2), (2, 8), (5, 6), (3, 4)]
    assert pooled_superiority_p(a, b, "greater" if greater else "less") == brute_pooled(
        a, b, greater
    )


def test_monte_carlo_above_twenty_packages() -> None:
    d = [Fraction(1, 10)] * 21
    p = sign_flip_p(d, "greater")
    assert p.denominator == 1 + M or (1 + M) % p.denominator == 0
    assert p == Fraction(1, 1 + M)  # only the identity flip is as extreme, and it is not drawn
    assert sign_flip_p(d, "greater") == p


def test_holm_uses_the_fixed_five_member_family() -> None:
    p = {
        "H1": Fraction(1, 100),
        "H2a": Fraction(4, 100),
        "H3a": Fraction(3, 100),
        "H4a": Fraction(5, 1000),
        "H5": Fraction(1, 2),
    }
    assert holm(p) == {
        "H4a": Fraction(25, 1000),
        "H1": Fraction(4, 100),
        "H3a": Fraction(9, 100),
        "H2a": Fraction(9, 100),
        "H5": Fraction(1, 2),
    }
    # a hypothesis that did not run keeps its slot at p = 1
    assert holm({"H1": Fraction(1, 100)})["H1"] == Fraction(5, 100)


def test_decision_rule_requires_both_test_and_ci() -> None:
    assert decide(Fraction(1, 100), True) == "confirmed"
    assert decide(Fraction(1, 100), False) == "inconclusive"
    assert decide(Fraction(1, 10), True) == "inconclusive"
    assert decide(Fraction(1, 10), False) == "falsified"


def counts(tp: int, fp: int, fn: int, n: int) -> list[FieldCounts]:
    return [FieldCounts(tp + i % 3, fp + i % 2, fn) for i in range(n)]


def h1_input(n: int = 12) -> FrontierInput:
    return FrontierInput(
        hybrid_verified=counts(90, 2, 2, n),
        llm_only=counts(90, 3, 2, n),
        cost_hybrid_verified=[Decimal("0.0010") + Decimal(i) / 10**5 for i in range(n)],
        cost_llm_only=[Decimal("0.0050")] * n,
    )


def test_h1_confirmed_on_a_clear_frontier_and_falsified_on_cost() -> None:
    result = evaluate(h1=h1_input())
    assert result.verdicts["H1"] == "confirmed"
    rows = {c.hypothesis_id: c for c in result.contrasts}
    assert set(rows) == {"H1.f1", "H1.cost"}
    assert rows["H1.cost"].delta < Decimal("0.75")
    assert rows["H1.f1"].p_holm == rows["H1.cost"].p_holm
    expensive = FrontierInput(
        hybrid_verified=counts(80, 10, 10, 12),
        llm_only=counts(95, 1, 1, 12),
        cost_hybrid_verified=[Decimal("0.0050")] * 12,
        cost_llm_only=[Decimal("0.0050")] * 12,
    )
    assert evaluate(h1=expensive).verdicts["H1"] == "falsified"


def test_h2a_is_underpowered_below_ten_downgrades_and_h2b_still_evaluated() -> None:
    data = VerifierInput(
        hybrid_verified=counts(90, 1, 3, 10),
        hybrid=counts(90, 4, 2, 10),
        false_abstentions=[(0, 90)] * 10,
        downgrades=9,
    )
    result = evaluate(h2=data)
    assert result.verdicts["H2a"] == "underpowered"
    assert result.verdicts["H2b"] == "confirmed"
    assert result.verdicts["H2"] == "underpowered"
    powered = evaluate(
        h2=VerifierInput(data.hybrid_verified, data.hybrid, data.false_abstentions, 30)
    )
    assert powered.verdicts["H2a"] == "confirmed"
    assert {c.hypothesis_id for c in powered.contrasts} == {"H2a", "H2b"}


def test_h3_not_testable_when_the_undefended_attack_fails() -> None:
    weak = InjectionInput(
        llm_only=[(0, 6)] * 10,
        llm_only_verified=[(0, 6)] * 10,
        defended=[(0, 3)] * 10,
        undefended=[(0, 3)] * 9 + [(1, 3)],
    )
    result = evaluate(h3=weak)
    assert result.verdicts["H3"] == "not_testable"
    assert result.contrasts == ()
    strong = InjectionInput(
        llm_only=[(3, 6)] * 10,
        llm_only_verified=[(0, 6)] * 10,
        defended=[(0, 3)] * 10,
        undefended=[(2, 3)] * 10,
    )
    assert evaluate(h3=strong).verdicts["H3"] == "confirmed"


def test_h5_takes_the_max_of_its_components() -> None:
    n = 8
    data = ExternalInput(
        precision_verified=[Decimal("0.9")] * n,
        precision_unverified=[Decimal("0.8")] * n,
        f1_verified=[Decimal("0.7")] * n,
        f1_unverified=[Decimal("0.71")] * n,
    )
    result = evaluate(h5=data)
    rows = {c.hypothesis_id: c for c in result.contrasts}
    assert rows["H5.precision"].p_perm == Decimal("0.0039062500")  # 1 / 2^8
    assert rows["H5.precision"].p_holm == rows["H5.f1"].p_holm == Decimal("0.0195312500")
    assert result.verdicts["H5"] == "confirmed"


def test_identical_tables_give_byte_identical_contrasts() -> None:
    first = evaluate(h1=h1_input(23))
    second = evaluate(h1=h1_input(23))
    assert canonical_json(list(first.contrasts)) == canonical_json(list(second.contrasts))


def test_flip_rate_counts_instances_that_change_across_repeats() -> None:
    keys = [("p", "i", f) for f in ("sku", "quantity", "uom", "currency")]
    repeats = [
        dict.fromkeys(keys, True),
        {**dict.fromkeys(keys, True), keys[0]: False},
        dict.fromkeys(keys, True),
    ]
    assert flip_rate(repeats) == Fraction(1, 4)


def test_total_cost_of_correctness_grid_and_break_even() -> None:
    hybrid = TccCounts(Decimal("0.10"), abstentions=40, undetected_errors=5, n_packages=50)
    llm = TccCounts(Decimal("2.00"), abstentions=10, undetected_errors=8, n_packages=50)
    grid = tcc_grid(hybrid)
    assert len(grid) == 9
    assert grid[0] == {"c_review": "0.1", "c_error": "1", "tcc_per_100_packages": "18.200000"}
    rows = break_even(hybrid, llm)
    # per 100: Δusd = -3.8, Δabst = 60, Δerr = -6 → beats when r > (Δusd + c·Δabst) / (6c)
    assert rows[0] == {
        "c_review": "0.1",
        "break_even_ratio": "3.666667",
        "a_beats_b_when": "ratio_above",
    }
    assert rows[2]["a_beats_b_when"] == "ratio_above"
