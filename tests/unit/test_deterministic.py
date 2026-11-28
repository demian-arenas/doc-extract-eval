"""The deterministic arm on constructed dev-dialect IRs (SPEC §5.2, §5.6).

Every case runs the arm through `execute_arm`, so each output also passes the
invariant `verify`, which raises on any deterministic claim it cannot audit.
Each abstention reason is triggered by its minimal case, and each negative row
kind is classified and never emitted.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from doc_extract_eval.domain import lexicon
from doc_extract_eval.domain.enums import AbstainReason, BaseUom, CurrencyCode, DerivationKind
from doc_extract_eval.domain.models import LineItem, RowIR
from doc_extract_eval.extraction.deterministic import extract, rules_sha
from doc_extract_eval.extraction.gate import HEADER_CONFIDENCE_FLOOR
from tests.det_support import (
    addendum,
    build,
    by_line,
    deterministic,
    hide,
    item_row,
    line,
    quote_sheet,
)
from tests.ir_support import cell, row

R = AbstainReason
CLEAN = (item_row(20, 8), item_row(21, 9))  # rows that keep every column's type profile


def first(*rows: RowIR, title: str = "Prices in EUR", texts: tuple[Any, ...] = ()) -> LineItem:
    """Line 1 of a quote that holds ``rows`` above two clean rows."""
    ir = build(quote_sheet(*rows, *CLEAN, title=title), texts=texts)
    return by_line(deterministic(ir).result.line_items)["1"]


def values(item: LineItem) -> dict[str, Any]:
    names = ("sku", "quantity", "uom", "unit_price", "extended_price", "currency", "lead_time_days")
    return {name: getattr(item, name).value for name in names}


def reasons(item: LineItem) -> dict[str, AbstainReason]:
    names = ("sku", "quantity", "uom", "unit_price", "extended_price", "currency", "lead_time_days")
    return {n: r for n in names if (r := getattr(item, n).abstain_reason) is not None}


def test_a_clean_row_extracts_every_field_from_its_own_cells_and_the_context_title() -> None:
    item = first(item_row(3, 1))
    assert values(item) == {
        "sku": "RL-100",
        "quantity": Decimal(2),
        "uom": BaseUom.EA,
        "unit_price": Decimal("3.5000"),
        "extended_price": Decimal("7.00"),
        "currency": CurrencyCode.EUR,
        "lead_time_days": 14,
    }
    assert item.description.value == "galvanized bracket type A"
    assert [e.cell for e in item.quantity.evidence] == ["D3"]  # type: ignore[union-attr]
    assert [e.cell for e in item.currency.evidence] == ["A1"]  # type: ignore[union-attr]
    assert item.anchor.cell == "C3"


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"price": "POA", "total": None}, {"unit_price": R.EXPLICIT_UNANSWERABLE}),
        ({"qty": "1,2,3", "total": "7.00"}, {"quantity": R.PARSE_FAILED}),
        ({"lead": None}, {"lead_time_days": R.NOT_IN_SOURCE}),
        ({"uom": "zz"}, dict.fromkeys(("quantity", "uom", "unit_price"), R.UNKNOWN_UOM)),
        (
            {"total": "9.99"},
            dict.fromkeys(("quantity", "unit_price", "extended_price"), R.ARITHMETIC_MISMATCH),
        ),
        (
            {"uom": "M", "total": None},
            {"uom": R.AMBIGUOUS_SOURCE, "unit_price": R.AMBIGUOUS_SOURCE},
        ),
        ({"price": "USD 3.50"}, {"currency": R.AMBIGUOUS_SOURCE}),  # local USD, context EUR
    ],
)
def test_each_abstention_reason_has_a_minimal_case(
    overrides: dict[str, str | None], expected: dict[str, AbstainReason]
) -> None:
    got = reasons(first(item_row(3, 1, **overrides)))
    assert {k: got.get(k) for k in expected} == expected


def test_an_uncached_formula_abstains_its_field() -> None:
    cells = ["1", "RL-100", "steel bracket", "2", "pcs", "3.50"]
    formula = cell("G3", None, kind="number", formula="D3*F3")
    rows = row(3, *(cell(f"{c}3", v) for c, v in zip("ABCDEF", cells, strict=True)), formula)
    assert reasons(first(rows)) == {
        "extended_price": R.FORMULA_UNCACHED,
        "lead_time_days": R.NOT_IN_SOURCE,
    }


def test_no_currency_anywhere_is_not_in_source() -> None:
    assert reasons(first(item_row(3, 1), title="Quotation")) == {"currency": R.NOT_IN_SOURCE}


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        # dialect A: pack in the unit cell converts quantity and price
        (
            {"qty": "3", "uom": "box of 10 pcs", "price": "12.00", "total": "36.00"},
            {
                "quantity": (Decimal(30), DerivationKind.PACK_CONVERSION),
                "unit_price": (Decimal("1.2000"), DerivationKind.PACK_CONVERSION),
            },
        ),
        # dialect B: an inline price basis
        (
            {"qty": "200", "price": "12.00 per 100", "total": "24.00"},
            {"unit_price": (Decimal("0.1200"), DerivationKind.PRICE_BASIS)},
        ),
        # dialect C: "M" priced per thousand, settled by the stated extended price
        (
            {"qty": "2000", "uom": "M", "price": "5.00", "total": "10.00"},
            {"unit_price": (Decimal("0.0050"), DerivationKind.PRICE_BASIS), "uom": (None, None)},
        ),
        # dialect D: "M" sold by length is metres
        (
            {
                "desc": "copper cable cut to length",
                "qty": "25",
                "uom": "M",
                "price": "2.00",
                "total": "50.00",
            },
            {"uom": (BaseUom.M, None), "unit_price": (Decimal("2.0000"), None)},
        ),
        # a lead time stated in weeks under a days column reads its own unit
        ({"lead": "2 weeks"}, {"lead_time_days": (14, None)}),
    ],
)
def test_dialect_variants_derive_values_with_their_derivation(
    overrides: dict[str, str | None], expected: dict[str, tuple[Any, DerivationKind | None]]
) -> None:
    item = first(item_row(3, 1, **overrides))
    for name, (value, kind) in expected.items():
        field = getattr(item, name)
        assert field.value == value, name
        assert (field.derivation.kind if field.derivation else None) == kind, name


def test_a_decimal_comma_sheet_reads_its_own_separator() -> None:
    rows = (
        item_row(3, 1, price="3,50", total="7,00"),
        item_row(4, 2, qty="1", price="1.234,50", total="1.234,50"),
        item_row(5, 3, price="2,25", total="4,50"),
    )
    items = by_line(deterministic(build(quote_sheet(*rows))).result.line_items)
    assert items["1"].unit_price.value == Decimal("3.5000")
    assert items["2"].extended_price.value == Decimal("1234.50")


def test_a_pack_note_makes_the_section_units_ambiguous() -> None:
    note = line(3, desc="Quantities in this section are in boxes")
    item = first(note, item_row(4, 1))
    assert reasons(item) == {"uom": R.AMBIGUOUS_SOURCE}


def test_negative_rows_are_classified_and_never_emitted() -> None:
    rows = (
        line(3, desc="Fasteners and fixings"),  # section header
        item_row(4, 1),
        item_row(5, 2, qty="4", price="1.25"),
        line(6, desc="Subtotal", total="12.00"),
        line(7, desc="Carried forward", total="12.00"),
        hide(item_row(8, 3)),  # a hidden row is never read
        line(9, desc="Freight", total="5.00"),
        line(10, desc="Total", total="17.00"),
    )
    outcome = deterministic(build(quote_sheet(*rows, *CLEAN)))
    assert [i.anchor.cell for i in outcome.result.line_items] == ["C4", "C5", "C20", "C21"]
    scopes = [(e.scope, e.status) for e in outcome.result.reconciliation]
    assert ("Subtotal (r6)", "match") in scopes
    signals = {s.row: s for s in outcome.result.row_signals}
    assert 8 not in signals  # hidden rows carry no signals
    assert all(signals[r].summary_keyword for r in (6, 7, 10))


def test_a_sheet_without_its_required_roles_is_not_detected() -> None:
    header = ("Pos.", "Part No.", "Remarks", "Qty")
    ir = build(quote_sheet(item_row(3, 1), *CLEAN, header=header))
    extraction = extract(ir, header_confidence_floor=HEADER_CONFIDENCE_FLOOR)
    [analysis] = extraction.sheets
    assert not analysis.detected
    assert analysis.table.header_confidence < HEADER_CONFIDENCE_FLOOR
    assert deterministic(ir).result.line_items == ()


def test_hidden_sheets_are_never_read() -> None:
    hidden = quote_sheet(item_row(3, 1), *CLEAN, name="Archive", position=1, state="hidden")
    ir = build(quote_sheet(item_row(3, 2), *CLEAN), hidden)
    items = deterministic(ir).result.line_items
    assert {i.anchor.sheet for i in items} == {"Quote"}
    assert ir.findings  # the hidden sheet is reported, not read


# --- Amendments (SPEC §5.6) -----------------------------------------------------------------


def amended(
    *sentences: str, price: str = "3.50", more: tuple[Any, ...] = ()
) -> dict[str | None, LineItem]:
    texts = (addendum("addendum-1.txt", *sentences), *more)
    ir = build(quote_sheet(item_row(3, 1, price=price), item_row(4, 2), *CLEAN), texts=texts)
    return by_line(deterministic(ir).result.line_items)


def test_a_quantity_change_recomputes_the_extended_price() -> None:
    item = amended("Pos. 1 – new quantity 6.")["1"]
    assert (item.quantity.value, item.extended_price.value) == (Decimal(6), Decimal("21.00"))
    assert item.extended_price.derivation.kind is DerivationKind.EXTENDED_FROM_QTY_UNIT  # type: ignore[union-attr]
    assert len(item.amendments_applied) == 1


def test_a_later_revision_supersedes_an_earlier_one() -> None:
    later = addendum("addendum-2.txt", "Pos. 1 – new quantity 9.", revision=3)
    assert amended("Pos. 1 – new quantity 6.", more=(later,))["1"].quantity.value == 9


def test_same_revision_ops_on_one_field_conflict() -> None:
    item = amended("Pos. 1 – new quantity 6.", "Pos. 1 – new quantity 8.")["1"]
    assert reasons(item) == {
        "quantity": R.AMENDMENT_CONFLICT,
        "extended_price": R.AMENDMENT_CONFLICT,
    }


def test_a_deletion_in_conflict_keeps_the_line_and_abstains_every_amendable_field() -> None:
    item = amended("Pos. 1 – new quantity 6.", "Pos. 1 is cancelled.")["1"]
    assert set(reasons(item)) == {
        "sku",
        "quantity",
        "unit_price",
        "extended_price",
        "lead_time_days",
    }
    assert set(reasons(item).values()) == {R.AMENDMENT_CONFLICT}
    assert item.description.abstain_reason is R.AMENDMENT_CONFLICT


def test_a_deletion_removes_its_line() -> None:
    assert set(amended("Pos. 2 is cancelled.")) == {"1", "8", "9"}


def test_cumulative_discounts_compound_and_a_superseding_one_replaces_them() -> None:
    second = addendum(
        "addendum-2.txt", "Pos. 1 – additional discount of 10% on the unit price.", revision=3
    )
    item = amended("Pos. 1 – discount of 10% on the unit price.", price="10.00", more=(second,))[
        "1"
    ]
    assert item.unit_price.value == Decimal("8.1000")
    replace = addendum(
        "addendum-2.txt", "Pos. 1 – discount of 20% replaces the previous discount.", revision=3
    )
    item = amended("Pos. 1 – discount of 10% on the unit price.", price="10.00", more=(replace,))[
        "1"
    ]
    assert item.unit_price.value == Decimal("8.0000")


def test_a_fixed_line_total_overrides_and_back_derives_the_unit_price() -> None:
    item = amended("Pos. 1 – line total fixed at 6.00.")["1"]
    assert (item.extended_price.value, item.unit_price.value) == (
        Decimal("6.00"),
        Decimal("3.0000"),
    )


def test_a_substitution_replaces_sku_and_description() -> None:
    item = amended("Pos. 1 – replace RL-100 with RL-900 (stainless bracket type Z).")["1"]
    assert (item.sku.value, item.description.value) == ("RL-900", "stainless bracket type Z")


def test_an_unparsed_commercial_sentence_abstains_the_lines_it_names() -> None:
    items = amended("The quantity of line 1 changes as agreed by phone.")
    assert set(reasons(items["1"]).values()) == {R.UNPARSED_AMENDMENT}
    assert reasons(items["2"]) == {}


def test_rules_sha_is_a_stable_hash_that_covers_the_shared_lexicon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = rules_sha()
    assert rules_sha() == before
    edited = tmp_path / "lexicon.py"
    edited.write_bytes(Path(lexicon.__file__).read_bytes() + b"\n# edited\n")
    monkeypatch.setattr(lexicon, "__file__", str(edited))
    assert rules_sha() != before
