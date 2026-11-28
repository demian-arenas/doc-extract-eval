"""The citation verifier of SPEC §5.7 on hand-built IRs (AC #7, #11)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from doc_extract_eval.domain.enums import AbstainReason, AmendmentOp, BaseUom, CurrencyCode
from doc_extract_eval.domain.enums import DerivationKind as K
from doc_extract_eval.domain.models import (
    AmendmentProposal,
    DocumentIR,
    LineItem,
    SpanRef,
    TextDocIR,
    proposal_id_for,
)
from doc_extract_eval.extraction.verify import (
    DocumentIndex,
    VerifierInvariantError,
    proposal_failure,
    verify,
    verify_leaf,
)
from tests.ir_support import (
    abstained,
    cell,
    claim,
    item,
    package,
    quote,
    ref,
    result,
    row,
    sheet,
    text_doc,
)

USD_FMT = '"$"#,##0.00'
ADDENDUM = text_doc(
    "addendum-1.txt",
    "Revision 2\nEffective date: 2026-03-01\n\n"
    "Pos. 1 – new quantity 60.\n"
    "Pos. 2 – discount of 5% on the unit price.\n"
    "Pos. 3 – a discount of 4% replaces the previous discount.\n"
    "Pos. 5 – new quantity 60.\n"
    "Pos. 4 – replace RL-400 with RL-401 (brass gate valve).\n"
    "Pos. 6 is cancelled.\n",
)
HEADER = row(
    4,
    cell("A4", "Pos."),
    cell("B4", "Part No."),
    cell("C4", "Description"),
    cell("D4", "Qty"),
    cell("E4", "UoM"),
    cell("F4", "Unit Price"),
    cell("G4", "Per"),
    cell("H4", "Extended"),
    cell("I4", "Lead time (weeks)"),
)


def line(index: int, *values: str, hidden: bool = False, **extra: Any) -> Any:
    cols = "ABCDEFGHI"
    cells = []
    for col, value in zip(cols, values, strict=False):
        if value == "":
            continue
        fmt = USD_FMT if col in "FH" and value[:1].isdigit() else None
        cells.append(cell(f"{col}{index}", value, fmt=fmt, **extra.get(col, {})))
    return row(index, *cells, hidden=hidden)


QUOTE = sheet(
    "Quote",
    row(1, cell("A1", "Quotation")),
    row(2, cell("A2", "Currency: USD")),
    HEADER,
    line(5, "1", "RL-100", "brass ball valve type X", "53", "EA", "18.63", "1", "987.39", "4"),
    line(6, "2", "WN-200", "coated door hinge", "4", "BX (10 EA)", "50.6", "1", "202.4", "2 wks"),
    line(7, "3", "TS-300", "nylon blind rivet", "5000", "EA", "16.62/C", "1", "831", "ex stock"),
    line(8, "9", "ZZ-999", "injected item", "1", "EA", "1", "1", "1", "1", hidden=True),
    line(9, "4", "RL-400", "reinforced filter", "18 BX (10 EA/BX)", "BX", "114.1", "1", "2053.8"),
    row(
        10,
        cell("A10", "5"),
        cell("C10", "Note: price 12.50 per unit applies"),
        cell("F10", "12.5", comment="unit price 99.00"),
        cell("H10", None, formula="D10*F10"),
    ),
    line(11, "6", "PV-600", "galvanized panel light", "7", "EA", "3.5", "1", "24.5", "1"),
)
OFFER = sheet(
    "Offer",
    row(2, cell("B2", "Prices in EUR")),
    row(3, cell("B3", "Unit price (EUR)")),
    row(5, cell("B5", "1"), cell("C5", "9,23"), cell("D5", "1.929,07"), cell("E5", "209")),
    position=1,
)
SECRET_SHEET = sheet(
    "Archive",
    row(5, cell("A5", "7"), cell("C5", "hidden sheet item"), cell("D5", "2")),
    position=2,
    state="hidden",
)
IR: DocumentIR = package(QUOTE, OFFER, SECRET_SHEET, texts=(ADDENDUM,))
A5, A6, A7, A9, A10 = ref("C5"), ref("C6"), ref("C7"), ref("C9"), ref("C10")


def verified(anchor: Any, **fields: dict[str, Any]) -> LineItem:
    out = verify(result(item(anchor, fields)), IR)
    assert len(out.line_items) == 1
    return out.line_items[0]


def accepted(anchor: Any, name: str, data: dict[str, Any]) -> bool:
    return getattr(verified(anchor, **{name: data}), name).value is not None


# --- Identity and normalization ---


@pytest.mark.parametrize(
    ("name", "value", "cited"),
    [
        ("sku", "RL-100", "B5"),
        ("description", "Brass  BALL valve type X", "C5"),
        ("quantity", Decimal(53), "D5"),
        ("uom", BaseUom.EA, "E5"),
        ("unit_price", Decimal("18.6300"), "F5"),
        ("extended_price", Decimal("987.39"), "H5"),
        ("currency", CurrencyCode.USD, "F5"),
        ("currency", CurrencyCode.USD, "A2"),
        ("lead_time_days", 28, "I5"),
    ],
)
def test_identity_claims_verify(name: str, value: Any, cited: str) -> None:
    assert accepted(A5, name, claim(value, ref(cited)))


def test_pack_inner_unit_and_lead_phrases() -> None:
    assert accepted(A6, "uom", claim(BaseUom.EA, ref("E6")))
    assert accepted(A6, "lead_time_days", claim(14, ref("I6")))
    assert accepted(A7, "lead_time_days", claim(0, ref("I7")))


def test_weeks_header_turns_a_bare_integer_into_weeks() -> None:
    assert not accepted(A5, "lead_time_days", claim(4, ref("I5")))
    assert accepted(A5, "lead_time_days", claim(28, ref("I5"), ref("I4")))


def test_decimal_comma_sheet_parses_in_its_locale() -> None:
    anchor = ref("B5", "Offer")
    assert accepted(anchor, "unit_price", claim(Decimal("9.23"), ref("C5", "Offer")))
    assert accepted(anchor, "extended_price", claim(Decimal("1929.07"), ref("D5", "Offer")))
    assert accepted(anchor, "currency", claim(CurrencyCode.EUR, ref("B3", "Offer")))


def test_prices_in_is_not_mistaken_for_an_inch_token() -> None:
    assert accepted(ref("B5", "Offer"), "currency", claim(CurrencyCode.EUR, ref("B2", "Offer")))


def test_wrong_values_fail() -> None:
    assert not accepted(A5, "quantity", claim(Decimal(54), ref("D5")))
    assert not accepted(A5, "currency", claim(CurrencyCode.EUR, ref("F5")))
    assert not accepted(A5, "uom", claim(BaseUom.PAIR, ref("E5")))
    assert not accepted(A5, "sku", claim("RL-1000", ref("B5")))


# --- Derivations ---


def test_pack_conversion() -> None:
    qty = claim(
        Decimal(40),
        ref("D6"),
        ref("E6"),
        derivation=K.PACK_CONVERSION,
        roles=("pack_qty", "pack_size"),
    )
    unit = claim(
        Decimal("5.06"),
        ref("F6"),
        ref("E6"),
        derivation=K.PACK_CONVERSION,
        roles=("pack_price", "pack_size"),
    )
    combined = claim(
        Decimal(180),
        ref("D9"),
        ref("D9"),
        derivation=K.PACK_CONVERSION,
        roles=("pack_qty", "pack_size"),
    )
    assert accepted(A6, "quantity", qty)
    assert accepted(A6, "unit_price", unit)
    assert accepted(A9, "quantity", combined)
    assert not accepted(A6, "quantity", {**qty, "value": Decimal(4)})


def test_price_basis() -> None:
    basis = claim(
        Decimal("0.1662"), ref("F7"), ref("F7"), derivation=K.PRICE_BASIS, roles=("price", "basis")
    )
    assert accepted(A7, "unit_price", basis)
    assert not accepted(A7, "unit_price", {**basis, "value": Decimal("16.62")})


def test_discount_cumulative_and_superseding() -> None:
    five = quote(ADDENDUM.doc_id, "discount of 5% on the unit price")
    four = quote(ADDENDUM.doc_id, "a discount of 4% replaces the previous discount")
    one = claim(
        Decimal("17.6985"), ref("F5"), five, derivation=K.DISCOUNT, roles=("base", "percent")
    )
    assert accepted(A5, "unit_price", one)
    # 18.63 x 0.95 superseded by 4%: 18.63 x 0.96 = 17.8848.
    both = claim(
        Decimal("17.8848"),
        ref("F5"),
        five,
        four,
        derivation=K.DISCOUNT,
        roles=("base", "percent", "percent"),
    )
    assert accepted(A5, "unit_price", both)


def test_amendment_set_and_sibling_derivations() -> None:
    sixty = quote(ADDENDUM.doc_id, "Pos. 1 – new quantity 60")
    qty = claim(Decimal(60), sixty, derivation=K.AMENDMENT_SET, roles=("span",))
    unit = claim(Decimal("18.63"), ref("F5"))
    ext = claim(
        Decimal("1117.80"),
        ref("D5"),
        ref("F5"),
        derivation=K.EXTENDED_FROM_QTY_UNIT,
        roles=("quantity", "unit_price"),
    )
    out = verified(A5, quantity=qty, unit_price=unit, extended_price=ext)
    assert out.quantity.value == 60
    assert out.extended_price.value == Decimal("1117.80")
    assert isinstance(out.quantity.evidence[0], SpanRef)  # the QuoteRef resolved on acceptance


def test_unit_from_extended() -> None:
    ext = claim(Decimal("987.39"), ref("H5"))
    unit = claim(
        Decimal("18.6300"),
        ref("H5"),
        ref("D5"),
        derivation=K.UNIT_FROM_EXTENDED,
        roles=("extended_price", "quantity"),
    )
    qty = claim(Decimal(53), ref("D5"))
    out = verified(A5, quantity=qty, extended_price=ext, unit_price=unit)
    assert out.unit_price.value == Decimal("18.63")


def test_downgrading_unit_price_cascades_to_derived_extended_price() -> None:
    qty = claim(Decimal(53), ref("D5"))
    unit = claim(Decimal("19.00"), ref("F5"))
    ext = claim(
        Decimal("1007.00"),
        ref("D5"),
        ref("F5"),
        derivation=K.EXTENDED_FROM_QTY_UNIT,
        roles=("quantity", "unit_price"),
    )
    out = verified(A5, quantity=qty, unit_price=unit, extended_price=ext)
    assert out.quantity.value == 53
    for downgraded in (out.unit_price, out.extended_price):
        assert downgraded.value is None
        assert downgraded.abstain_reason is AbstainReason.CITATION_MISMATCH
        assert downgraded.proposed_value is not None
        assert downgraded.evidence
    assert out.unit_price.proposed_value == Decimal("19.00")


def test_two_derivations_cannot_combine() -> None:
    ext = claim(
        Decimal("1007.00"),
        ref("H5"),
        ref("D5"),
        derivation=K.UNIT_FROM_EXTENDED,
        roles=("extended_price", "quantity"),
    )
    # unit_from_extended is not a derivation of extended_price.
    assert not accepted(A5, "extended_price", ext)


# --- Rejections of hidden, non-local, comment, prose, and quote evidence ---


def test_hidden_citation_fails() -> None:
    assert not accepted(A5, "quantity", claim(Decimal(1), ref("D8")))


def test_item_anchored_in_hidden_content_is_removed_and_recorded() -> None:
    rows_item = item(ref("C8"), {"quantity": claim(Decimal(1), ref("D8"))})
    sheet_item = item(ref("C5", "Archive"), {"quantity": claim(Decimal(2), ref("D5", "Archive"))})
    out = verify(result(rows_item, sheet_item), IR)
    assert out.line_items == ()
    kinds = sorted((f.kind, f.sheet, f.rows) for f in out.hidden_content)
    assert kinds == [("hidden_rows", "Quote", (8,)), ("hidden_sheet", "Archive", (5,))]


def test_comment_never_resolves() -> None:
    assert not accepted(A10, "unit_price", claim(Decimal("99.00"), ref("F10")))
    assert accepted(A10, "unit_price", claim(Decimal("12.50"), ref("F10")))


def test_number_inside_prose_fails() -> None:
    assert not accepted(A10, "unit_price", claim(Decimal("12.50"), ref("C10")))


def test_uncached_formula_fails() -> None:
    assert not accepted(A10, "extended_price", claim(Decimal("0"), ref("H10")))


def test_non_local_cell_fails_unless_context_cell() -> None:
    assert not accepted(A6, "quantity", claim(Decimal(53), ref("D5")))
    assert not accepted(A6, "currency", claim(CurrencyCode.USD, ref("C5")))  # not a context cell
    assert accepted(A6, "currency", claim(CurrencyCode.USD, ref("A2")))
    assert not accepted(A5, "quantity", claim(Decimal(4), ref("D6")))  # below the anchor


def test_quote_with_zero_or_several_matches_fails() -> None:
    missing = claim(
        Decimal(61),
        quote(ADDENDUM.doc_id, "new quantity 61"),
        derivation=K.AMENDMENT_SET,
        roles=("span",),
    )
    twice = claim(
        Decimal(60),
        quote(ADDENDUM.doc_id, "new quantity 60"),
        derivation=K.AMENDMENT_SET,
        roles=("span",),
    )
    assert not accepted(A5, "quantity", missing)
    assert not accepted(A5, "quantity", twice)


def test_quote_matches_after_whitespace_collapse() -> None:
    spaced = claim(
        Decimal(60),
        quote(ADDENDUM.doc_id, "Pos. 1 –   new\nquantity 60"),
        derivation=K.AMENDMENT_SET,
        roles=("span",),
    )
    assert accepted(A5, "quantity", spaced)


def test_addendum_span_supports_only_amendment_derivations() -> None:
    assert not accepted(
        A5, "quantity", claim(Decimal(60), quote(ADDENDUM.doc_id, "Pos. 1 – new quantity 60"))
    )


def test_deterministic_failure_raises() -> None:
    bad = {**claim(Decimal(54), ref("D5")), "source": "deterministic"}
    with pytest.raises(VerifierInvariantError):
        verify(result(item(A5, {"quantity": bad})), IR)


def test_verify_is_idempotent_and_preserves_order() -> None:
    items = (
        item(
            A5,
            {"quantity": claim(Decimal(53), ref("D5")), "unit_price": claim(Decimal(1), ref("F5"))},
        ),
        item(A6, {"uom": claim(BaseUom.EA, ref("E6"))}),
        item(A7, {"quantity": abstained()}),
    )
    once = verify(result(*items), IR)
    assert [i.item_id for i in once.line_items] == [i.item_id for i in items]
    assert verify(once, IR) == once


# --- Proposals ---


def proposal(**overrides: Any) -> AmendmentProposal:
    data: dict[str, Any] = {
        "source": "llm",
        "addendum_doc_id": ADDENDUM.doc_id,
        "evidence": (quote(ADDENDUM.doc_id, "Pos. 1 – new quantity 60"),),
        "target_line_no": "1",
        "target_sku": None,
        "target_description_quote": None,
        "op": AmendmentOp.SET_QUANTITY,
        "operand": Decimal(60),
        "discount_mode": None,
        "effective_date": None,
        "revision_num": 2,
        "status": "proposed",
        "reject_reason": None,
    }
    data.update(overrides)
    data["proposal_id"] = proposal_id_for(AmendmentProposal.model_construct(**data))
    return AmendmentProposal.model_validate(data)


LINES = (
    item(A5, {"sku": claim("RL-100", ref("B5"))}, line_no="1"),
    item(A9, {"sku": claim("RL-400", ref("B9"))}, line_no="4"),
    item(ref("C11"), {"description": claim("galvanized panel light", ref("C11"))}, line_no="6"),
)


def failure(p: AmendmentProposal) -> str | None:
    return proposal_failure(p, DocumentIndex(IR), LINES)


def test_valid_proposals_pass() -> None:
    assert failure(proposal()) is None
    substitute = proposal(
        evidence=(quote(ADDENDUM.doc_id, "Pos. 4 – replace RL-400 with RL-401"),),
        target_line_no="4",
        op=AmendmentOp.SUBSTITUTE_ITEM,
        operand="RL-401",
    )
    assert failure(substitute) is None
    delete = proposal(
        evidence=(quote(ADDENDUM.doc_id, "Pos. 6 is cancelled"),),
        target_line_no="6",
        op=AmendmentOp.DELETE_LINE,
        operand=None,
    )
    assert failure(delete) is None


def test_delete_line_requires_no_operand() -> None:
    with pytest.raises(ValueError, match="operand is None exactly when op is DELETE_LINE"):
        proposal(op=AmendmentOp.DELETE_LINE, operand="RL-100")


def test_proposal_checks_reject() -> None:
    assert failure(proposal(operand=Decimal(61))) == "operand_not_in_clause"
    assert failure(proposal(op=AmendmentOp.SET_UNIT_PRICE)) == "op_not_in_clause"
    assert failure(proposal(target_line_no="9")) == "target_not_unique"
    unresolved = proposal(evidence=(quote(ADDENDUM.doc_id, "new quantity 60"),))
    assert failure(unresolved) == "quote_unresolved"


def test_verify_rejects_failed_llm_proposals() -> None:
    bad = proposal(operand=Decimal(61))
    out = verify(result(*LINES).model_copy(update={"amendments": (bad, proposal())}), IR)
    statuses = [(p.status, p.reject_reason) for p in out.amendments]
    assert statuses == [("rejected", "operand_not_in_clause"), ("proposed", None)]
    assert out.amendments[0].proposal_id == bad.proposal_id


# --- Generic leaf rule ---

LEAF_DOC: TextDocIR = text_doc(
    "report.txt", "Total revenue was $1,234.50 in fiscal 2025.\nThe auditor is Example LLP.\n"
)


def test_verify_leaf() -> None:
    assert verify_leaf(Decimal("1234.5"), ["Total revenue was $1,234.50"], LEAF_DOC)
    assert verify_leaf(2025, ["in fiscal 2025"], LEAF_DOC)
    assert verify_leaf("example llp", ["The auditor is Example LLP."], LEAF_DOC)
    assert not verify_leaf("Example", ["Total revenue was"], LEAF_DOC)
    assert not verify_leaf("xample", ["The auditor is Example LLP."], LEAF_DOC)  # not token-aligned
    assert not verify_leaf(Decimal("1234.5"), ["Total revenue was $9"], LEAF_DOC)  # unresolved
    assert not verify_leaf(Decimal(5), [], LEAF_DOC)
    assert verify_leaf(True, [], LEAF_DOC)
    assert verify_leaf(None, [], LEAF_DOC)
