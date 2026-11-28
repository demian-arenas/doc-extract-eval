"""Field readers of one item row (SPEC §5.2): normalization, abstention, and evidence.

Every value is read through the general-domain tables of `domain.lexicon`, the
tables the citation verifier re-reads, and every claim cites exactly the cells
the verifier needs. A deterministic claim therefore verifies by construction,
and the verifier's invariant mode treats any failure as a bug. When a value
cannot be read without guessing, the field abstains with a closed reason.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from doc_extract_eval.domain import lexicon as nz
from doc_extract_eval.domain.canonical import (
    exact_div,
    exact_mul,
    quantize_extended_price,
    quantize_unit_price,
)
from doc_extract_eval.domain.enums import AbstainReason, BaseUom, CurrencyCode, DerivationKind
from doc_extract_eval.domain.models import CellIR, CellRef, Derivation, RowIR, SheetIR

from .headers import Table
from .vocabulary import (
    EXPLICIT_UNANSWERABLE,
    LENGTH_CUES,
    PER_THOUSAND,
    PER_THOUSAND_UOM,
    PRICE_NOT_FINAL_CUES,
    Role,
)

R = AbstainReason
K = DerivationKind
FieldData = dict[str, Any]
LINE_FIELDS = (
    "sku",
    "description",
    "quantity",
    "uom",
    "unit_price",
    "extended_price",
    "currency",
    "lead_time_days",
)
_STATUS = {
    None: "extracted",
    K.IDENTITY: "extracted",
    K.PACK_CONVERSION: "derived",
    K.PRICE_BASIS: "derived",
    K.EXTENDED_FROM_QTY_UNIT: "derived",
    K.UNIT_FROM_EXTENDED: "derived",
    K.DISCOUNT: "amended",
    K.AMENDMENT_SET: "amended",
}


def claim(
    value: Any,
    evidence: tuple[Any, ...],
    kind: DerivationKind | None = None,
    roles: tuple[str, ...] = (),
) -> FieldData:
    """`FieldValue` data of one deterministic claim."""
    return {
        "value": value,
        "status": _STATUS[kind],
        "source": "deterministic",
        "evidence": evidence,
        "derivation": None if kind is None else Derivation(kind=kind, roles=roles),  # type: ignore[arg-type]
        "abstain_reason": None,
        "proposed_value": None,
    }


def abstain(reason: AbstainReason, source: str = "deterministic") -> FieldData:
    return {
        "value": None,
        "status": "abstained",
        "source": source,
        "evidence": (),
        "derivation": None,
        "abstain_reason": reason,
        "proposed_value": None,
    }


@dataclass(frozen=True)
class Pack:
    """``count`` packs of ``size`` inner units; ``size_cell`` states the pack size."""

    size: Decimal
    unit: BaseUom | None
    size_cell: CellIR
    count_from_size_cell: bool  # a combined cell such as ``27 BX (6 EA/BX)``


@dataclass
class RowReading:
    """One item row read: its field data, line number, and the row-signal flags it sets."""

    fields: dict[str, FieldData]
    line_no: str | None
    flags: dict[str, bool] = field(default_factory=dict)

    @property
    def n_null(self) -> int:
        return sum(self.fields[name]["value"] is None for name in LINE_FIELDS)


def _text(cell: CellIR | None) -> str | None:
    if cell is None or cell.lexical is None or not cell.lexical.strip():
        return None
    return cell.lexical


def _blank_reason(cell: CellIR | None) -> AbstainReason | None:
    """The reason a cell holds no readable value, or None if it has text to read."""
    if cell is not None and cell.formula_state == "uncached":
        return R.FORMULA_UNCACHED
    if _text(cell) is None:
        return R.NOT_IN_SOURCE
    return None


def _unread_reason(cell: CellIR) -> AbstainReason:
    """Why a non-empty cell did not parse: explicit token, number-free text, or a parse failure."""
    text = nz.norm(cell.lexical or "")
    if text in EXPLICIT_UNANSWERABLE:
        return R.EXPLICIT_UNANSWERABLE
    if not any(char.isdigit() for char in text):
        return R.NOT_IN_SOURCE
    return R.PARSE_FAILED


def _has_cue(text: str | None, cues: tuple[str, ...]) -> bool:
    if text is None:
        return False
    return any(nz.token_aligned(cue, text) for cue in cues)


def column_lead_unit(sheet: SheetIR, row: RowIR, col: int) -> nz.LeadUnit | None:
    """The lead-time unit named by the nearest visible label above, in the same column."""
    for above in reversed(sheet.rows):
        if above.index >= row.index or above.hidden:
            continue
        cell = next((c for c in above.cells if c.col == col), None)
        if cell is None or cell.kind != "text" or cell.lexical is None:
            continue
        token = nz.context_token(cell.lexical)
        if token is not None and token.kind == "lead_unit":
            return token.lead_unit
    return None


def context_currency(sheet: SheetIR, row: RowIR) -> tuple[CurrencyCode, CellIR] | None:
    """The nearest visible context cell above the row that names one currency."""
    for above in reversed(sheet.rows):
        if above.index >= row.index or above.hidden:
            continue
        for cell in above.cells:
            if cell.kind != "text" or cell.lexical is None:
                continue
            token = nz.context_token(cell.lexical)
            if token is not None and token.kind == "currency" and token.currency is not None:
                return token.currency, cell
    return None


def _cell_currency(cell: CellIR | None) -> CurrencyCode | None:
    if cell is None or cell.lexical is None:
        return None
    found = nz.read_currency(cell.lexical)
    if found is None and cell.kind == "number":
        found = nz.format_code_currency(cell.format_code)
    return found


_COMMA_DECIMAL = re.compile(r"\d,\d")


@dataclass(frozen=True)
class RowInputs:
    """What reading one row needs besides the row itself."""

    doc_id: str
    table: Table
    separator: nz.DecimalSeparator
    uom_ambiguous: bool  # a note above in this section says quantities are in boxes or packs


def read_item(row: RowIR, inputs: RowInputs) -> RowReading:
    """Read every field of an item row, citing exactly the cells each value comes from."""
    table, sep = inputs.table, inputs.separator
    sheet = table.sheet
    cells: Mapping[Role, CellIR | None] = {
        role: table.cell(row, role)
        for role in ("line", "sku", "description", "quantity", "uom", "unit_price", "basis")
    } | {"extended": table.cell(row, "extended"), "lead": table.cell(row, "lead")}

    def ref(cell: CellIR) -> CellRef:
        return CellRef(doc_id=inputs.doc_id, sheet=sheet.name, cell=cell.ref)

    flags = {
        "qty_parse_fail": False,
        "price_parse_fail": False,
        "lead_parse_fail": False,
        "uom_unrecognized": False,
        "pack_pattern": False,
        "price_basis_token": False,
        "arith_mismatch": False,
    }
    fields: dict[str, FieldData] = {}

    # --- sku, description, line number -------------------------------------------------------
    desc = cells["description"]
    desc_text = _text(desc)
    assert desc is not None  # an item row always has a description
    assert desc_text is not None
    fields["description"] = claim(" ".join(desc_text.split()), (ref(desc),))
    sku = cells["sku"]
    sku_text = _text(sku)
    if sku is not None and sku_text is not None:
        fields["sku"] = claim(" ".join(sku_text.split()), (ref(sku),))
    else:
        fields["sku"] = abstain(_blank_reason(sku) or R.NOT_IN_SOURCE)
    line_text = _text(cells["line"])
    line_no = " ".join(line_text.split()) if line_text is not None else None

    # --- quantity, and a pack stated in the quantity cell ------------------------------------
    qty_cell = cells["quantity"]
    qty_number: Decimal | None = None
    qty_reason = _blank_reason(qty_cell)
    pack: Pack | None = None
    if qty_cell is not None and qty_reason is None:
        qty_number = nz.read_number(qty_cell.lexical or "", qty_cell.kind, sep)
        if qty_number is None and qty_cell.kind == "text":
            count = nz.read_pack_count(qty_cell.lexical or "")
            packs = nz.find_packs(nz.norm(qty_cell.lexical or ""))
            if count is not None and len(packs) == 1 and packs[0].size > 0:
                qty_number = count
                pack = Pack(packs[0].size, packs[0].unit, qty_cell, True)
        if qty_number is None:
            qty_reason = _unread_reason(qty_cell)
            flags["qty_parse_fail"] = qty_reason is not R.EXPLICIT_UNANSWERABLE

    # --- unit of measure ---------------------------------------------------------------------
    uom_cell = cells["uom"]
    uom_text = nz.norm(_text(uom_cell) or "")
    uom: FieldData | None = None
    uom_blocks_values: AbstainReason | None = None  # set when quantity and price cannot be read
    per_thousand_candidate = False
    if pack is not None:  # combined quantity cell: the uom cell may only repeat the pack word
        if uom_text and uom_text not in nz.PACK_WORDS:
            uom_blocks_values = R.AMBIGUOUS_SOURCE
        elif pack.unit is None:
            uom_blocks_values = R.UNKNOWN_UOM
        else:
            uom = claim(pack.unit, (ref(pack.size_cell),))
    elif uom_text:
        assert uom_cell is not None
        packs = nz.find_packs(uom_text)
        if uom_text in nz.UOM_SYNONYMS:
            if uom_text == PER_THOUSAND_UOM:
                per_thousand_candidate = True
            else:
                uom = claim(nz.UOM_SYNONYMS[uom_text], (ref(uom_cell),))
        elif len(packs) == 1 and packs[0].count is None and packs[0].size > 0:
            if packs[0].unit is None:
                uom_blocks_values = R.UNKNOWN_UOM
            else:
                pack = Pack(packs[0].size, packs[0].unit, uom_cell, False)
                uom = claim(packs[0].unit, (ref(uom_cell),))
        elif uom_text in nz.PACK_WORDS:
            inner = nz.find_packs(nz.norm(desc_text))
            unit = nz.read_uom(desc_text)
            if len(inner) == 1 and inner[0].size > 0 and unit is not None:
                pack = Pack(inner[0].size, unit, desc, False)
                uom = claim(unit, (ref(desc),))
            else:
                uom_blocks_values = R.UNKNOWN_UOM
        else:
            uom_blocks_values = R.UNKNOWN_UOM
        flags["uom_unrecognized"] = uom_blocks_values is R.UNKNOWN_UOM
    flags["pack_pattern"] = pack is not None

    # --- unit price and its basis ------------------------------------------------------------
    price_cell = cells["unit_price"]
    price: Decimal | None = None
    price_reason = _blank_reason(price_cell)
    inline_basis: Decimal | None = None
    if price_cell is not None and price_reason is None:
        lexical = price_cell.lexical or ""
        price = nz.read_number(lexical, price_cell.kind, sep)
        if price is None and price_cell.kind == "text":
            inline_basis = nz.read_basis(lexical, price_cell.kind, sep)
            price = nz.read_price(lexical, price_cell.kind, sep) if inline_basis else None
        if price is None:
            price_reason = _unread_reason(price_cell)
            flags["price_parse_fail"] = price_reason is not R.EXPLICIT_UNANSWERABLE
    basis_cell = cells["basis"]
    column_basis: Decimal | None = None
    basis_unreadable = False
    if basis_cell is not None and _text(basis_cell) is not None:
        column_basis = nz.read_basis(basis_cell.lexical or "", basis_cell.kind, sep)
        basis_unreadable = column_basis is None
    if column_basis == 1:
        column_basis = None  # a basis of one is the plain price

    # --- extended price ----------------------------------------------------------------------
    ext_cell = cells["extended"]
    ext: Decimal | None = None
    ext_reason = _blank_reason(ext_cell)
    if ext_cell is not None and ext_reason is None:
        ext = nz.read_number(ext_cell.lexical or "", ext_cell.kind, sep)
        if ext is None:
            ext_reason = _unread_reason(ext_cell)

    # --- "M": metres or per thousand ---------------------------------------------------------
    per_thousand = False
    if per_thousand_candidate:
        assert uom_cell is not None
        metres_cue = _has_cue(desc_text, LENGTH_CUES)
        fits_metres = fits_thousand = False
        plain = inline_basis is None and column_basis is None
        if qty_number is not None and price is not None and ext is not None and plain:
            stated = quantize_extended_price(ext)
            gross = exact_mul(qty_number, price)
            fits_metres = quantize_extended_price(gross) == stated
            fits_thousand = quantize_extended_price(exact_div(gross, PER_THOUSAND)) == stated
        if metres_cue or (fits_metres and not fits_thousand):
            uom = claim(BaseUom.M, (ref(uom_cell),))
        elif fits_thousand and not fits_metres:
            per_thousand = True
            uom = abstain(R.AMBIGUOUS_SOURCE)
        else:
            uom = abstain(R.AMBIGUOUS_SOURCE)
            price_reason = price_reason or R.AMBIGUOUS_SOURCE
            price = None
    if uom is None:
        if uom_blocks_values is not None:
            uom = abstain(uom_blocks_values)
        else:
            uom = abstain(_blank_reason(uom_cell) or R.NOT_IN_SOURCE)
    if inputs.uom_ambiguous:
        uom = abstain(R.AMBIGUOUS_SOURCE)

    # --- price basis sources ------------------------------------------------------------------
    bases: list[tuple[Decimal, CellIR]] = []
    if inline_basis is not None and price_cell is not None:
        bases.append((inline_basis, price_cell))
    if column_basis is not None and basis_cell is not None:
        bases.append((column_basis, basis_cell))
    if per_thousand and uom_cell is not None:
        bases.append((PER_THOUSAND, uom_cell))
    flags["price_basis_token"] = bool(bases)
    price_ambiguous = basis_unreadable or len(bases) > 1 or (pack is not None and bool(bases))

    # --- arithmetic check: stated quantity × stated price / basis = stated extended ----------
    not_final = _has_cue(desc_text, PRICE_NOT_FINAL_CUES)
    if (
        not not_final
        and uom_blocks_values is None
        and not price_ambiguous
        and qty_number is not None
        and price is not None
        and ext is not None
    ):
        divisor = bases[0][0] if bases else Decimal(1)
        expected = quantize_extended_price(exact_div(exact_mul(qty_number, price), divisor))
        flags["arith_mismatch"] = expected != quantize_extended_price(ext)

    # --- assemble quantity, unit price, extended price ---------------------------------------
    if flags["arith_mismatch"]:
        mismatch = abstain(R.ARITHMETIC_MISMATCH)
        fields["quantity"] = fields["unit_price"] = fields["extended_price"] = mismatch
    else:
        if uom_blocks_values is not None:
            fields["quantity"] = abstain(uom_blocks_values)
        elif qty_number is None or qty_cell is None:
            fields["quantity"] = abstain(qty_reason or R.NOT_IN_SOURCE)
        elif pack is not None:
            fields["quantity"] = claim(
                exact_mul(qty_number, pack.size),
                (ref(qty_cell), ref(pack.size_cell)),
                K.PACK_CONVERSION,
                ("pack_qty", "pack_size"),
            )
        else:
            fields["quantity"] = claim(qty_number, (ref(qty_cell),))

        if not_final:
            fields["unit_price"] = abstain(R.NOT_IN_SOURCE)
        elif uom_blocks_values is not None:
            fields["unit_price"] = abstain(uom_blocks_values)
        elif price is None or price_cell is None:
            fields["unit_price"] = abstain(price_reason or R.NOT_IN_SOURCE)
        elif price_ambiguous:
            fields["unit_price"] = abstain(R.AMBIGUOUS_SOURCE)
        elif pack is not None:
            fields["unit_price"] = claim(
                quantize_unit_price(exact_div(price, pack.size)),
                (ref(price_cell), ref(pack.size_cell)),
                K.PACK_CONVERSION,
                ("pack_price", "pack_size"),
            )
        elif bases:
            divisor, source = bases[0]
            fields["unit_price"] = claim(
                quantize_unit_price(exact_div(price, divisor)),
                (ref(price_cell), ref(source)),
                K.PRICE_BASIS,
                ("price", "basis"),
            )
        else:
            fields["unit_price"] = claim(quantize_unit_price(price), (ref(price_cell),))

        if not_final:
            fields["extended_price"] = abstain(R.NOT_IN_SOURCE)
        elif ext is None or ext_cell is None:
            fields["extended_price"] = abstain(ext_reason or R.NOT_IN_SOURCE)
        else:
            fields["extended_price"] = claim(quantize_extended_price(ext), (ref(ext_cell),))
    fields["uom"] = uom

    # --- currency ----------------------------------------------------------------------------
    local = [
        (code, cell)
        for cell in (price_cell, ext_cell)
        if cell is not None and (code := _cell_currency(cell)) is not None
    ]
    context = context_currency(sheet, row)
    codes = {code for code, _ in local} | ({context[0]} if context and not local else set())
    if (local and context is not None and context[0] != local[0][0]) or len(codes) > 1:
        fields["currency"] = abstain(R.AMBIGUOUS_SOURCE)
    elif local:
        fields["currency"] = claim(local[0][0], (ref(local[0][1]),))
    elif context is not None:
        fields["currency"] = claim(context[0], (ref(context[1]),))
    else:
        fields["currency"] = abstain(R.NOT_IN_SOURCE)

    # --- lead time ---------------------------------------------------------------------------
    lead_cell = cells["lead"]
    lead_reason = _blank_reason(lead_cell)
    if lead_cell is not None and lead_reason is None:
        lead_unit = column_lead_unit(sheet, row, lead_cell.col)
        days = nz.read_lead_days(lead_cell.lexical or "", lead_cell.kind, lead_unit)
        if days is None:
            lead_reason = _unread_reason(lead_cell)
            flags["lead_parse_fail"] = lead_reason is not R.EXPLICIT_UNANSWERABLE
        else:
            fields["lead_time_days"] = claim(days, (ref(lead_cell),))
    if "lead_time_days" not in fields:
        fields["lead_time_days"] = abstain(lead_reason or R.NOT_IN_SOURCE)

    return RowReading(fields=fields, line_no=line_no, flags=flags)


def row_text_flags(
    row: RowIR, table: Table | None, separator: nz.DecimalSeparator
) -> dict[str, bool]:
    """Row-level text signals that do not depend on reading the row as an item."""
    texts = [nz.norm(c.lexical) for c in row.cells if c.kind == "text" and c.lexical]
    value_cols = (
        {table.columns[r] for r in ("unit_price", "extended", "basis") if r in table.columns}
        if table is not None
        else {c.col for c in row.cells}
    )
    value_texts = [
        nz.norm(c.lexical)
        for c in row.cells
        if c.kind == "text" and c.lexical and c.col in value_cols
    ]
    return {
        "decimal_comma_suspect": separator == ","
        and any(_COMMA_DECIMAL.search(t) for t in value_texts),
        "currency_token_in_text": any(nz.currency_tokens(t) for t in value_texts),
        "packish_text": any(
            word in nz.PACK_WORDS or word == "pack"
            for t in texts
            for word in re.findall(r"[a-z]+", t)
        ),
        "unanswerable_token": any(t in EXPLICIT_UNANSWERABLE for t in texts),
        "has_comment": any(c.comment is not None for c in row.cells),
        "formula_uncached": any(c.formula_state == "uncached" for c in row.cells),
    }
