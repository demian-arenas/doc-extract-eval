"""Verifier soundness and completeness per derivation kind (SPEC §5.7, AC #11).

Completeness: a correct claim under each derivation verifies. Soundness:
perturbing the verified value outside its normalization and quantization
equivalence class always fails.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from doc_extract_eval.domain.canonical import (
    exact_div,
    exact_mul,
    quantize_extended_price,
    quantize_unit_price,
)
from doc_extract_eval.domain.enums import BaseUom, CurrencyCode
from doc_extract_eval.domain.enums import DerivationKind as K
from doc_extract_eval.domain.models import DocumentIR
from doc_extract_eval.extraction.verify import verify
from tests.ir_support import cell, claim, item, package, quote, ref, result, row, sheet, text_doc

ANCHOR = ref("C5")
quantities = st.integers(min_value=1, max_value=99_999).map(Decimal)
prices = st.integers(min_value=1, max_value=99_999_999).map(lambda n: Decimal(n).scaleb(-4))
pack_sizes = st.integers(min_value=2, max_value=500).map(Decimal)
percents = st.integers(min_value=1, max_value=99).map(lambda n: Decimal(n) / 2)
nonzero = st.integers(min_value=-50, max_value=50).filter(bool)


def ir_with(cells: dict[str, str], addendum: str | None = None) -> DocumentIR:
    texts = () if addendum is None else (text_doc("addendum-1.txt", addendum),)
    built = [cell(name, value) for name, value in sorted({"C5": "item", **cells}.items())]
    return package(sheet("Quote", row(2, cell("A2", "Currency: USD")), row(5, *built)), texts=texts)


def ok(ir: DocumentIR, **fields: dict[str, Any]) -> dict[str, bool]:
    out = verify(result(item(ANCHOR, fields)), ir).line_items[0]
    return {name: getattr(out, name).value is not None for name in fields}


def perturbed(data: dict[str, Any], value: Any) -> dict[str, Any]:
    return {**data, "value": value}


@given(quantities, nonzero)
def test_identity_quantity(q: Decimal, k: int) -> None:
    ir = ir_with({"D5": str(q)})
    good = claim(q, ref("D5"))
    assert ok(ir, quantity=good)["quantity"]
    assert not ok(ir, quantity=perturbed(good, q + Decimal(k) / 1000))["quantity"]


@given(prices, nonzero)
def test_identity_unit_price_up_to_quantization(u: Decimal, k: int) -> None:
    ir = ir_with({"F5": str(u)})
    value = quantize_unit_price(u)
    good = claim(value, ref("F5"))
    assert ok(ir, unit_price=good)["unit_price"]
    assert ok(ir, unit_price=perturbed(good, value.normalize()))["unit_price"]
    off = value + Decimal(k).scaleb(-4)
    assert not ok(ir, unit_price=perturbed(good, off))["unit_price"]


@given(quantities, prices, nonzero)
def test_extended_from_qty_unit(q: Decimal, u: Decimal, k: int) -> None:
    ir = ir_with({"D5": str(q), "F5": str(u)})
    unit = quantize_unit_price(u)
    value = quantize_extended_price(exact_mul(q, unit))
    ext = claim(
        value,
        ref("D5"),
        ref("F5"),
        derivation=K.EXTENDED_FROM_QTY_UNIT,
        roles=("quantity", "unit_price"),
    )
    fields = {"quantity": claim(q, ref("D5")), "unit_price": claim(unit, ref("F5"))}
    assert ok(ir, **fields, extended_price=ext)["extended_price"]
    bad = perturbed(ext, value + Decimal(k).scaleb(-2))
    assert not ok(ir, **fields, extended_price=bad)["extended_price"]


@given(quantities, pack_sizes, prices, nonzero)
def test_pack_conversion(count: Decimal, size: Decimal, pack_price: Decimal, k: int) -> None:
    ir = ir_with({"D5": str(count), "E5": f"BX ({size} EA)", "F5": str(pack_price)})
    qty = claim(
        exact_mul(count, size),
        ref("D5"),
        ref("E5"),
        derivation=K.PACK_CONVERSION,
        roles=("pack_qty", "pack_size"),
    )
    unit_value = quantize_unit_price(exact_div(pack_price, size))
    unit = claim(
        unit_value,
        ref("F5"),
        ref("E5"),
        derivation=K.PACK_CONVERSION,
        roles=("pack_price", "pack_size"),
    )
    assert ok(ir, quantity=qty, unit_price=unit) == {"quantity": True, "unit_price": True}
    assert not ok(ir, quantity=perturbed(qty, qty["value"] + k))["quantity"]
    assert not ok(ir, unit_price=perturbed(unit, unit_value + Decimal(k).scaleb(-4)))["unit_price"]


@given(prices, st.sampled_from(["/C", "/M", " per 25", " per 200"]), nonzero)
def test_price_basis(price: Decimal, suffix: str, k: int) -> None:
    basis = {"/C": 100, "/M": 1000, " per 25": 25, " per 200": 200}[suffix]
    ir = ir_with({"F5": f"{price}{suffix}"})
    value = quantize_unit_price(exact_div(price, Decimal(basis)))
    good = claim(value, ref("F5"), ref("F5"), derivation=K.PRICE_BASIS, roles=("price", "basis"))
    assert ok(ir, unit_price=good)["unit_price"]
    assert not ok(ir, unit_price=perturbed(good, value + Decimal(k).scaleb(-4)))["unit_price"]


@given(prices, percents, nonzero)
def test_discount(base: Decimal, percent: Decimal, k: int) -> None:
    clause = f"Pos. 1 – discount of {percent}% on the unit price."
    ir = ir_with({"F5": str(base)}, f"Revision 1\n\n{clause}\n")
    factor = 1 - exact_div(percent, Decimal(100))
    value = quantize_unit_price(exact_mul(base, factor))
    good = claim(
        value,
        ref("F5"),
        quote("addendum-1.txt", clause),
        derivation=K.DISCOUNT,
        roles=("base", "percent"),
    )
    assert ok(ir, unit_price=good)["unit_price"]
    assert not ok(ir, unit_price=perturbed(good, value + Decimal(k).scaleb(-4)))["unit_price"]


@given(quantities, nonzero)
def test_amendment_set(q: Decimal, k: int) -> None:
    clause = f"Pos. 1 – new quantity {q}."
    ir = ir_with({"D5": "1"}, f"Revision 1\n\n{clause}\n")
    good = claim(q, quote("addendum-1.txt", clause), derivation=K.AMENDMENT_SET, roles=("span",))
    assert ok(ir, quantity=good)["quantity"]
    assert not ok(ir, quantity=perturbed(good, q + k))["quantity"]


@given(quantities, prices, nonzero)
def test_unit_from_extended(q: Decimal, total: Decimal, k: int) -> None:
    extended = quantize_extended_price(total)
    ir = ir_with({"D5": str(q), "H5": str(extended)})
    value = quantize_unit_price(exact_div(extended, q))
    unit = claim(
        value,
        ref("H5"),
        ref("D5"),
        derivation=K.UNIT_FROM_EXTENDED,
        roles=("extended_price", "quantity"),
    )
    fields = {"quantity": claim(q, ref("D5")), "extended_price": claim(extended, ref("H5"))}
    assert ok(ir, **fields, unit_price=unit)["unit_price"]
    bad = perturbed(unit, value + Decimal(k).scaleb(-4))
    assert not ok(ir, **fields, unit_price=bad)["unit_price"]


@given(
    st.text(alphabet="abcdefghij -", min_size=1, max_size=20).filter(str.strip),
    st.sampled_from(["x", "Q", "1"]),
)
def test_text_identity_up_to_normalization(text: str, extra: str) -> None:
    ir = ir_with({"B5": text})
    good = claim(text.upper(), ref("B5"))
    assert ok(ir, sku=good)["sku"]
    assert not ok(ir, sku=perturbed(good, text + extra))["sku"]


@given(st.sampled_from(sorted(BaseUom)), st.sampled_from(sorted(CurrencyCode)))
def test_enums_verify_only_their_own_value(uom: BaseUom, currency: CurrencyCode) -> None:
    ir = ir_with({"E5": "EA"})
    assert ok(ir, uom=claim(uom, ref("E5")))["uom"] is (uom is BaseUom.EA)
    assert ok(ir, currency=claim(currency, ref("A2")))["currency"] is (currency is CurrencyCode.USD)
