"""Counter-based draws (SPEC §6.1): the pinned formula, bit for bit."""

from __future__ import annotations

import hashlib
from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from evals.synth.rng import Draws, draw

texts = st.text(st.characters(exclude_categories=["Cs"]), max_size=40)


def test_draw_matches_independently_computed_vectors() -> None:
    # Computed outside Python: printf 'seed\x1fpackage\x1fpath' | shasum -a 256, first 8 bytes.
    assert draw("dev-v1", "dev-A-01", "slot/clean/0/sku") == 9559385878772746875
    assert draw("", "", "") == 13315424740766375340


@given(texts, texts, texts)
def test_draw_is_the_first_eight_digest_bytes(seed: str, package_id: str, path: str) -> None:
    digest = hashlib.sha256(f"{seed}\x1f{package_id}\x1f{path}".encode()).digest()
    assert draw(seed, package_id, path) == int.from_bytes(digest[:8], "big")


@given(texts, st.integers(-50, 50), st.integers(0, 100))
def test_integer_and_money_stay_in_range_and_on_step(path: str, low: int, span: int) -> None:
    d = Draws("s", "p")
    assert low <= d.integer(path, low, low + span) <= low + span
    value = d.money(path, "1.00", "9.99", step="0.05")
    assert Decimal("1.00") <= value <= Decimal("9.99")
    assert value % Decimal("0.05") == 0


@given(st.lists(st.integers(), unique=True, max_size=12), st.randoms(use_true_random=False))
def test_ordering_ignores_input_order_and_survives_additions(
    options: list[int], rng: object
) -> None:
    d = Draws("s", "p")
    shuffled = list(options)
    rng.shuffle(shuffled)  # type: ignore[attr-defined]
    assert d.ordering("rows", options) == d.ordering("rows", shuffled)
    grown = d.ordering("rows", [*options, 10**9])
    assert [x for x in grown if x != 10**9] == d.ordering("rows", options)
