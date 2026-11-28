"""Canonical JSON round trip, exact decimal rendering, and ROUND_HALF_UP (SPEC §2)."""

from __future__ import annotations

from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from doc_extract_eval.domain.canonical import (
    canonical_json,
    decimal_str,
    quantize,
    quantize_extended_price,
    quantize_unit_price,
)
from doc_extract_eval.domain.models import DocumentIR, LineItem
from doc_extract_eval.domain.semantic import build_document_ir
from tests.strategies import decimals, line_items, text_sets, workbooks

wide_decimals = st.decimals(allow_nan=False, allow_infinity=False)


@given(line_items())
def test_line_items_round_trip_through_canonical_json(item: LineItem) -> None:
    encoded = canonical_json(item)
    again = LineItem.model_validate_json(encoded)
    assert again == item
    assert canonical_json(again) == encoded


@given(workbooks(), text_sets())
def test_document_irs_round_trip_through_canonical_json(workbook: object, texts: object) -> None:
    ir = build_document_ir("p", workbook, texts)  # type: ignore[arg-type]
    encoded = canonical_json(ir)
    again = DocumentIR.model_validate_json(encoded)
    assert again == ir
    assert canonical_json(again) == encoded


@given(wide_decimals)
def test_decimal_str_is_exact_positional_and_canonical(value: Decimal) -> None:
    rendered = decimal_str(value)
    assert Decimal(rendered) == value
    assert "E" not in rendered
    assert "e" not in rendered
    assert decimal_str(Decimal(rendered)) == rendered
    if "." in rendered:
        assert not rendered.endswith("0")


@given(wide_decimals, st.integers(0, 6))
def test_equal_values_render_identically(value: Decimal, zeros: int) -> None:
    padded = Decimal(f"{value:f}{'.' if '.' not in f'{value:f}' else ''}{'0' * zeros}")
    assert decimal_str(padded) == decimal_str(value)


def half_up_oracle(value: Decimal, places: int) -> Decimal:
    """Integer-only ROUND_HALF_UP (ties away from zero), independent of the decimal module."""
    sign, digits, exponent = value.as_tuple()
    assert isinstance(exponent, int)
    magnitude = int("".join(map(str, digits)) or "0")
    shift = exponent + places
    if shift >= 0:
        rounded = magnitude * 10**shift
    else:
        denominator = 10**-shift
        rounded = (2 * magnitude + denominator) // (2 * denominator)
    return Decimal((sign, tuple(int(d) for d in str(rounded)), -places))


@given(st.integers(-(10**9), 10**9), st.integers(1, 6))
def test_quantize_rounds_exact_half_boundaries_away_from_zero(units: int, extra: int) -> None:
    # value = units + 0.5 at the quantum: an exact tie, then nudged one ulp either side.
    tie = (Decimal(units) + Decimal("0.5")) * Decimal("0.0001")
    nudge = Decimal(1).scaleb(-(4 + extra))
    expected_tie = Decimal(units + 1 if units >= 0 else units) * Decimal("0.0001")
    assert quantize_unit_price(tie) == half_up_oracle(tie, 4)
    assert quantize_unit_price(tie) == expected_tie
    assert quantize_unit_price(tie - nudge) == half_up_oracle(tie - nudge, 4)
    assert quantize_unit_price(tie + nudge) == half_up_oracle(tie + nudge, 4)


@given(decimals, st.sampled_from([2, 4]))
def test_quantize_matches_the_integer_oracle(value: Decimal, places: int) -> None:
    quantum = Decimal(1).scaleb(-places)
    assert quantize(value, quantum) == half_up_oracle(value, places)


def test_half_cent_and_half_basis_point_ties() -> None:
    assert quantize_extended_price(Decimal("2.345")) == Decimal("2.35")
    assert quantize_extended_price(Decimal("-2.345")) == Decimal("-2.35")
    assert quantize_extended_price(Decimal("2.3449999")) == Decimal("2.34")
    assert quantize_unit_price(Decimal("0.00005")) == Decimal("0.0001")
    assert quantize_unit_price(Decimal("2.66583333")) == Decimal("2.6658")
