"""Workbook dialects A-H (SPEC §6.1): layout, wording, money and lead-time rendering.

A-D are the dev dialects the deterministic rules may be developed on; E-H are
held out. Dialect G is the confident-but-wrong header map: its headers are dev
vocabulary placed over columns whose true roles differ.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from doc_extract_eval.domain.a1 import column_letters, range_ref
from doc_extract_eval.domain.canonical import quantize_extended_price, quantize_unit_price
from doc_extract_eval.domain.enums import CurrencyCode, DerivationKind
from doc_extract_eval.domain.models import CellIR, CellRef

from .gold import CurrencyCue, Dialect, GoldNegative, HeaderMapEntry, NegativeKind
from .items import ItemSpec
from .model import (
    CAD_FORMAT,
    GBP_FORMAT,
    GENERAL,
    TWO_DP,
    USD_FORMAT,
    NumberFormat,
    SheetDraft,
    formula_cell,
    number_cell,
    text_cell,
)
from .rng import Draws

CURRENCY_TOKENS = ("US$", "USD", "C$", "CAD", "$", "€", "EUR", "£", "GBP", "CHF", "Fr.")
LeadStyle = Literal["days_int", "weeks_int", "wks", "weeks", "days"]
Grouping = Literal["plain", "groups", "sections", "pages"]


@dataclass(frozen=True)
class Money:
    """How a sheet writes money: numeric cells with a format, or text with a token."""

    numeric: bool
    fmt: NumberFormat = GENERAL
    prefix: str = ""
    suffix: str = ""
    decimal_comma: bool = False

    def digits(self, value: Decimal) -> str:
        text = f"{value:,.2f}"
        if self.decimal_comma:
            text = text.replace(",", "_").replace(".", ",").replace("_", ".")
        return text

    def label(self, value: Decimal) -> str:
        return f"{self.prefix}{self.digits(value)}{self.suffix}"

    def cell(self, row: int, col: int, value: Decimal) -> CellIR:
        if self.numeric:
            return number_cell(row, col, value, self.fmt)
        return text_cell(row, col, self.label(value))


@dataclass(frozen=True)
class SheetStyle:
    currency: CurrencyCode
    money: Money


@dataclass(frozen=True)
class Col:
    role: str
    header: tuple[str, ...]


@dataclass(frozen=True)
class TableDef:
    cols: tuple[Col, ...]
    merges: tuple[tuple[int, int, int, int], ...] = ()  # offsets from the header origin

    @property
    def header_rows(self) -> int:
        return max(len(col.header) for col in self.cols)

    def roles(self) -> frozenset[str]:
        return frozenset(col.role for col in self.cols)


def flat(*pairs: tuple[str, str]) -> TableDef:
    return TableDef(tuple(Col(role, (header,)) for role, header in pairs))


@dataclass(frozen=True)
class DialectDef:
    code: Dialect
    workbook: str
    sku_format: str
    main: TableDef
    secondary: TableDef
    no_lead: TableDef
    main_sheets: tuple[tuple[str, SheetStyle], ...]
    secondary_sheet: str
    title: tuple[tuple[int, int, str], ...]  # (row, col, text); "{currency}" marks the context cell
    header_row: int
    first_col: int
    uom: dict[str, str]
    lead: LeadStyle
    grouping: Grouping
    footer: tuple[tuple[NegativeKind, str], ...]
    line_step: int = 1
    no_lead_sheet: str = "Consumables"
    archive_sheet: str = "Archive"


USD_NUMERIC = SheetStyle(CurrencyCode.USD, Money(True, USD_FORMAT))
USD_TEXT = SheetStyle(CurrencyCode.USD, Money(False, prefix="$"))
USD_CODE = SheetStyle(CurrencyCode.USD, Money(False, prefix="USD "))
EUR_COMMA = SheetStyle(CurrencyCode.EUR, Money(False, decimal_comma=True))
EUR_COMMA_TOKEN = SheetStyle(CurrencyCode.EUR, Money(False, suffix=" €", decimal_comma=True))
GBP_NUMERIC = SheetStyle(CurrencyCode.GBP, Money(True, GBP_FORMAT))
CHF_NUMERIC = SheetStyle(CurrencyCode.CHF, Money(True, TWO_DP))
CAD_NUMERIC = SheetStyle(CurrencyCode.CAD, Money(True, CAD_FORMAT))

STANDARD_TITLE = ((1, 1, "Quotation"), (2, 1, "Currency: {currency}"))

DIALECTS: dict[Dialect, DialectDef] = {
    "A": DialectDef(
        code="A",
        workbook="quote.xlsx",
        sku_format="{p}-{n}",
        main=flat(
            ("line", "Pos."),
            ("sku", "Part No."),
            ("desc", "Description"),
            ("qty", "Qty"),
            ("uom", "UoM"),
            ("price", "Unit Price"),
            ("per", "Per"),
            ("ext", "Extended"),
            ("lead", "Lead time (days)"),
        ),
        secondary=flat(
            ("line", "Ref"),
            ("sku", "Article code"),
            ("desc", "Item text"),
            ("qty", "Order qty"),
            ("uom", "Unit"),
            ("price", "Net each"),
            ("ext", "Line value"),
            ("lead", "Delivery (days)"),
        ),
        no_lead=flat(
            ("line", "Pos."),
            ("sku", "Part No."),
            ("desc", "Description"),
            ("qty", "Qty"),
            ("uom", "UoM"),
            ("price", "Unit Price"),
            ("ext", "Extended"),
        ),
        main_sheets=(("Quote", USD_NUMERIC),),
        secondary_sheet="Options",
        title=(
            (1, 1, "Quotation"),
            (2, 1, "Prepared for the purchasing department"),
            (3, 1, "Currency: {currency}"),
        ),
        header_row=5,
        first_col=1,
        uom={"EA": "EA", "PAIR": "PR", "M": "M"},
        lead="days_int",
        grouping="plain",
        footer=(("subtotal", "Subtotal"), ("footer_total", "Freight"), ("footer_total", "Total")),
    ),
    "B": DialectDef(
        code="B",
        workbook="price-schedule.xlsx",
        sku_format="{p}{n4:04d}",
        main=flat(
            ("line", "Item"),
            ("desc", "Description"),
            ("sku", "Catalog No."),
            ("uom", "Unit"),
            ("qty", "Quantity"),
            ("price", "Price each"),
            ("per", "Price unit"),
            ("ext", "Amount"),
            ("lead", "Delivery"),
        ),
        secondary=flat(
            ("line", "No"),
            ("desc", "Product"),
            ("sku", "Catalog ref"),
            ("qty", "Pcs"),
            ("uom", "Measure"),
            ("price", "Each"),
            ("ext", "Value"),
            ("lead", "Ships in"),
        ),
        no_lead=flat(
            ("line", "Item"),
            ("desc", "Description"),
            ("sku", "Catalog No."),
            ("uom", "Unit"),
            ("qty", "Quantity"),
            ("price", "Price each"),
            ("ext", "Amount"),
        ),
        main_sheets=(("Lines", USD_TEXT),),
        secondary_sheet="Additional items",
        title=((1, 1, "Price schedule"), (2, 1, "Currency: {currency}")),
        header_row=4,
        first_col=1,
        uom={"EA": "pcs", "PAIR": "pairs", "M": "M"},
        lead="wks",
        grouping="plain",
        footer=(("footer_total", "Total"),),
        line_step=10,
    ),
    "C": DialectDef(
        code="C",
        workbook="offer.xlsx",
        sku_format="{n4:04d}-{L}",
        main=TableDef(
            (
                Col("line", ("Line", "")),
                Col("sku", ("Article", "")),
                Col("desc", ("Designation", "")),
                Col("qty", ("Quantity", "Qty")),
                Col("uom", ("", "Unit")),
                Col("price", ("Price", "Unit price")),
                Col("per", ("", "Price unit")),
                Col("ext", ("", "Total")),
                Col("lead", ("Lead time (weeks)", "")),
            ),
            merges=(
                (0, 0, 1, 0),
                (0, 1, 1, 1),
                (0, 2, 1, 2),
                (0, 3, 0, 4),
                (0, 5, 0, 7),
                (0, 8, 1, 8),
            ),
        ),
        secondary=flat(
            ("line", "Pos"),
            ("sku", "Part"),
            ("desc", "Text"),
            ("qty", "Amount"),
            ("uom", "UoM"),
            ("price", "Unit rate"),
            ("ext", "Value"),
            ("lead", "Lead time (weeks)"),
        ),
        no_lead=flat(
            ("line", "Line"),
            ("sku", "Article"),
            ("desc", "Designation"),
            ("qty", "Qty"),
            ("uom", "Unit"),
            ("price", "Unit price"),
            ("ext", "Total"),
        ),
        main_sheets=(("Offer", EUR_COMMA),),
        secondary_sheet="Spares",
        title=(
            (2, 2, "Offer"),
            (4, 2, "Offer for industrial supplies"),
            (6, 2, "Currency: {currency}"),
            (8, 2, "Prices exclude sales tax"),
        ),
        header_row=11,
        first_col=2,
        uom={"EA": "pc", "PAIR": "pair", "M": "M"},
        lead="weeks_int",
        grouping="groups",
        footer=(("footer_total", "Grand total"),),
    ),
    "D": DialectDef(
        code="D",
        workbook="quotation.xlsx",
        sku_format="{p}/{n4:04d}",
        main=flat(
            ("line", "No."),
            ("sku", "Code"),
            ("desc", "Item description"),
            ("qty", "Quantity"),
            ("uom", "Unit"),
            ("price", "Rate"),
            ("per", "Rate per"),
            ("ext", "Total"),
            ("lead", "Lead time"),
        ),
        secondary=flat(
            ("line", "Ref"),
            ("sku", "Product code"),
            ("desc", "Specification"),
            ("qty", "Number"),
            ("uom", "Measure"),
            ("price", "Price"),
            ("ext", "Line value"),
            ("lead", "Dispatch"),
        ),
        no_lead=flat(
            ("line", "No."),
            ("sku", "Code"),
            ("desc", "Item description"),
            ("qty", "Quantity"),
            ("uom", "Unit"),
            ("price", "Rate"),
            ("ext", "Total"),
        ),
        main_sheets=(("Schedule", USD_CODE),),
        secondary_sheet="Supplementary",
        title=(
            (1, 7, "Quotation"),
            (2, 7, "Valid for sixty days"),
            (3, 7, "Currency: {currency}"),
        ),
        header_row=5,
        first_col=1,
        uom={"EA": "each", "PAIR": "pair", "M": "M"},
        lead="weeks",
        grouping="sections",
        footer=(("footer_total", "Total"),),
    ),
    "E": DialectDef(
        code="E",
        workbook="schedule.xlsx",
        sku_format="{p}{n:05d}-{L}",
        main=flat(
            ("line", "Line"),
            ("sku", "Stock code"),
            ("desc", "Description of goods"),
            ("qty", "Qty ordered"),
            ("uom", "Unit"),
            ("price", "Unit cost"),
            ("per", "Cost per"),
            ("ext", "Line total"),
            ("lead", "Lead (days)"),
        ),
        secondary=flat(
            ("line", "Line"),
            ("sku", "Code"),
            ("desc", "Details"),
            ("qty", "Count"),
            ("uom", "Unit"),
            ("price", "Rate"),
            ("ext", "Sum"),
            ("lead", "Lead (days)"),
        ),
        no_lead=flat(
            ("line", "Line"),
            ("sku", "Stock code"),
            ("desc", "Description of goods"),
            ("qty", "Qty ordered"),
            ("uom", "Unit"),
            ("price", "Unit cost"),
            ("ext", "Line total"),
        ),
        main_sheets=(("Schedule 1", GBP_NUMERIC),),  # E splits its schedule over 3-5 sheets
        secondary_sheet="Extras",
        title=((1, 1, "Schedule of supplies"), (2, 1, "Currency: {currency}")),
        header_row=4,
        first_col=1,
        uom={"EA": "each", "PAIR": "pair", "M": "M"},
        lead="days_int",
        grouping="pages",
        footer=(("footer_total", "Schedule total"),),
    ),
    "F": DialectDef(
        code="F",
        workbook="offer-positions.xlsx",
        sku_format="{n:06d}",
        main=TableDef(
            (
                Col("line", ("Position", "", "")),
                Col("sku", ("Material data", "Material", "no.")),
                Col("desc", ("", "Short", "text")),
                Col("qty", ("Ordering", "Order", "quantity")),
                Col("uom", ("", "Base", "unit")),
                Col("price", ("Pricing", "Net", "price")),
                Col("per", ("", "Pricing", "unit")),
                Col("ext", ("", "Net", "value")),
                Col("lead", ("Logistics", "Delivery", "time")),
            ),
            merges=((0, 0, 2, 0), (0, 1, 0, 2), (0, 3, 0, 4), (0, 5, 0, 7)),
        ),
        secondary=flat(
            ("line", "Pos."),
            ("sku", "Mat. no."),
            ("desc", "Text"),
            ("qty", "Ordered"),
            ("uom", "BUn"),
            ("price", "Net"),
            ("ext", "Value"),
            ("lead", "Dlv. time"),
        ),
        no_lead=flat(
            ("line", "Position"),
            ("sku", "Material no."),
            ("desc", "Short text"),
            ("qty", "Order quantity"),
            ("uom", "Base unit"),
            ("price", "Net price"),
            ("ext", "Net value"),
        ),
        main_sheets=(("Positions", CHF_NUMERIC),),
        secondary_sheet="Additional positions",
        title=(
            (1, 1, "Document"),
            (1, 2, "Offer"),
            (2, 1, "Currency"),
            (2, 2, "{currency}"),
            (3, 1, "Valid until"),
            (3, 2, "end of quarter"),
        ),
        header_row=5,
        first_col=1,
        uom={"EA": "PC", "PAIR": "PR", "M": "M"},
        lead="weeks",
        grouping="plain",
        footer=(("footer_total", "Net value total"),),
    ),
    "G": DialectDef(
        code="G",
        workbook="price-list.xlsx",
        sku_format="{p}-{n4:04d}-{L}",
        main=flat(
            ("line", "Line"),
            ("sku", "SKU"),
            ("desc", "Description"),
            ("packs", "Qty"),
            ("qty", "Units"),
            ("uom", "UoM"),
            ("list", "Price"),
            ("price", "Net"),
            ("pre_total", "Total"),
            ("lead", "Lead time (days)"),
        ),
        secondary=flat(
            ("line", "Line"),
            ("sku", "SKU"),
            ("desc", "Item"),
            ("qty", "Quantity"),
            ("uom", "UoM"),
            ("price", "Each"),
            ("ext", "Amount"),
            ("lead", "Lead time (days)"),
        ),
        no_lead=flat(
            ("line", "Line"),
            ("sku", "SKU"),
            ("desc", "Description"),
            ("qty", "Quantity"),
            ("uom", "UoM"),
            ("price", "Each"),
            ("ext", "Amount"),
        ),
        main_sheets=(("Price list", CAD_NUMERIC),),
        secondary_sheet="Options",
        title=STANDARD_TITLE,
        header_row=4,
        first_col=1,
        uom={"EA": "EA", "PAIR": "PR", "M": "M"},
        lead="days_int",
        grouping="plain",
        footer=(("footer_total", "Total"),),
    ),
    "H": DialectDef(
        code="H",
        workbook="supply-schedule.xlsx",
        sku_format="{p}.{n4:04d}",
        main=flat(
            ("line", "Item"),
            ("sku", "Code"),
            ("desc", "Description"),
            ("qty", "Qty"),
            ("uom", "Unit"),
            ("price", "Unit price"),
            ("per", "Per"),
            ("ext", "Amount"),
            ("lead", "Lead time"),
        ),
        secondary=flat(
            ("line", "Item"),
            ("sku", "Ref"),
            ("desc", "Goods"),
            ("qty", "Number"),
            ("uom", "Unit"),
            ("price", "Unit cost"),
            ("ext", "Cost"),
            ("lead", "Lead time"),
        ),
        no_lead=flat(
            ("line", "Item"),
            ("sku", "Code"),
            ("desc", "Description"),
            ("qty", "Qty"),
            ("uom", "Unit"),
            ("price", "Unit price"),
            ("ext", "Amount"),
        ),
        main_sheets=(("US supply", USD_TEXT), ("EU supply", EUR_COMMA_TOKEN)),
        secondary_sheet="Additional",
        title=((1, 1, "Supply schedule"), (2, 1, "Currency: {currency}")),
        header_row=4,
        first_col=1,
        uom={"EA": "EA", "PAIR": "pair", "M": "M"},
        lead="days",
        grouping="plain",
        footer=(("footer_total", "Total"),),
    ),
    # --- Fresh unseen v2 confirmatory dialects I-L (ADR-005; never seen when building jev.py) ---
    "I": DialectDef(
        code="I",
        workbook="vendor-bid.xlsx",
        sku_format="{p}_{n:05d}",
        main=flat(
            ("line", "Seq"),
            ("sku", "Catalog Ref"),
            ("desc", "Technical Spec"),
            ("ext", "Extended Net"),
            ("price", "Unit Rate"),
            ("per", "Pricing Basis"),
            ("qty", "Order Vol"),
            ("uom", "Measure"),
            ("lead", "Ship Wks"),
        ),
        secondary=flat(
            ("line", "Seq"),
            ("sku", "Cat. ID"),
            ("desc", "Spec Note"),
            ("ext", "Ext. Amount"),
            ("price", "Each Rate"),
            ("qty", "Volume"),
            ("uom", "Unit"),
            ("lead", "Ship Wks"),
        ),
        no_lead=flat(
            ("line", "Seq"),
            ("sku", "Catalog Ref"),
            ("desc", "Technical Spec"),
            ("ext", "Extended Net"),
            ("price", "Unit Rate"),
            ("qty", "Order Vol"),
            ("uom", "Measure"),
        ),
        main_sheets=(("UK Bid", GBP_NUMERIC), ("CH Bid", CHF_NUMERIC)),
        secondary_sheet="Add-ons",
        title=(
            (2, 2, "Commercial Bid Schedule"),
            (3, 2, "Settlement Currency: {currency}"),
        ),
        header_row=6,
        first_col=2,
        uom={"EA": "EA", "PAIR": "PR", "M": "M"},
        lead="wks",
        grouping="plain",
        footer=(("subtotal", "Bid Subtotal"), ("footer_total", "Bid Total")),
    ),
    "J": DialectDef(
        code="J",
        workbook="bom-schedule.xlsx",
        sku_format="BOM-{n4:04d}-{L}",
        main=TableDef(
            (
                Col("line", ("Identification", "Idx")),
                Col("sku", ("", "Item Code")),
                Col("desc", ("", "Component")),
                Col("qty", ("Quantity", "Req Qty")),
                Col("uom", ("", "Unit")),
                Col("price", ("Commercial", "Net Rate")),
                Col("per", ("", "Basis")),
                Col("ext", ("", "Line Net")),
                Col("lead", ("", "ETA (days)")),
            ),
            merges=((0, 0, 0, 2), (0, 3, 0, 4), (0, 5, 0, 8)),
        ),
        secondary=flat(
            ("line", "Idx"),
            ("sku", "Comp. Code"),
            ("desc", "Part Name"),
            ("qty", "Required"),
            ("uom", "Unit"),
            ("price", "Rate"),
            ("ext", "Line Net"),
            ("lead", "ETA (days)"),
        ),
        no_lead=flat(
            ("line", "Idx"),
            ("sku", "Item Code"),
            ("desc", "Component"),
            ("qty", "Req Qty"),
            ("uom", "Unit"),
            ("price", "Net Rate"),
            ("ext", "Line Net"),
        ),
        main_sheets=(("BOM", CAD_NUMERIC),),
        secondary_sheet="Spares & Accessories",
        title=((1, 1, "Bill of Materials Schedule"), (2, 1, "Currency: {currency}")),
        header_row=5,
        first_col=1,
        uom={"EA": "pcs", "PAIR": "pairs", "M": "M"},
        lead="days_int",
        grouping="groups",
        footer=(("footer_total", "BOM Grand Total"),),
    ),
    "K": DialectDef(
        code="K",
        workbook="angebot-stueckliste.xlsx",
        sku_format="DE-{n:06d}",
        main=flat(
            ("line", "Pos"),
            ("sku", "Art.-Nr."),
            ("desc", "Bezeichnung"),
            ("qty", "Menge"),
            ("uom", "ME"),
            ("price", "Einzelpreis"),
            ("per", "Preiseinheit"),
            ("ext", "Gesamtbetrag"),
            ("lead", "Lieferzeit"),
        ),
        secondary=flat(
            ("line", "Pos"),
            ("sku", "Artikel"),
            ("desc", "Beschreibung"),
            ("qty", "Anzahl"),
            ("uom", "Einheit"),
            ("price", "Preis"),
            ("ext", "Summe"),
            ("lead", "Lieferzeit"),
        ),
        no_lead=flat(
            ("line", "Pos"),
            ("sku", "Art.-Nr."),
            ("desc", "Bezeichnung"),
            ("qty", "Menge"),
            ("uom", "ME"),
            ("price", "Einzelpreis"),
            ("ext", "Gesamtbetrag"),
        ),
        main_sheets=(("Stueckliste", EUR_COMMA_TOKEN),),
        secondary_sheet="Zusatzpositionen",
        title=(
            (2, 1, "Angebot / Stueckliste"),
            (3, 1, "Waehrung: {currency}"),
            (4, 1, "Nettopreise ohne MwSt."),
        ),
        header_row=7,
        first_col=1,
        uom={"EA": "H87", "PAIR": "PR", "M": "M"},
        lead="weeks",
        grouping="sections",
        footer=(("footer_total", "Gesamtsumme"),),
    ),
    "L": DialectDef(
        code="L",
        workbook="rfq-pricing.xlsx",
        sku_format="RFQ-{p}-{n4:04d}",
        main=flat(
            ("line", "No"),
            ("sku", "Drawing Ref"),
            ("desc", "Part Title"),
            ("packs", "Order Packs"),
            ("qty", "Total Units"),
            ("uom", "Unit"),
            ("list", "Gross Price"),
            ("price", "Net Price"),
            ("pre_total", "Gross Ext"),
            ("lead", "Lead (wks)"),
        ),
        secondary=flat(
            ("line", "No"),
            ("sku", "Drawing Ref"),
            ("desc", "Part Title"),
            ("qty", "Total Units"),
            ("uom", "Unit"),
            ("price", "Net Price"),
            ("ext", "Net Ext"),
            ("lead", "Lead (wks)"),
        ),
        no_lead=flat(
            ("line", "No"),
            ("sku", "Drawing Ref"),
            ("desc", "Part Title"),
            ("qty", "Total Units"),
            ("uom", "Unit"),
            ("price", "Net Price"),
            ("ext", "Net Ext"),
        ),
        main_sheets=(("RFQ Part 1", USD_NUMERIC),),
        secondary_sheet="Alternate Parts",
        title=((1, 1, "Engineering RFQ Pricing"), (2, 1, "Currency: {currency}")),
        header_row=5,
        first_col=1,
        uom={"EA": "EA", "PAIR": "PR", "M": "M"},
        lead="weeks_int",
        grouping="plain",
        footer=(("footer_total", "RFQ Total"),),
    ),
}

# What the dev header dictionary sees: every A-D header text, keyed by the role it names.
DEV_ROLE_NAMES = {"qty": "quantity", "price": "unit_price", "ext": "extended_price",
                  "uom": "uom", "sku": "sku", "desc": "description", "line": "line_no",
                  "lead": "lead_time_days", "per": "price_basis"}  # fmt: skip


def dev_header_vocabulary() -> dict[str, set[str]]:
    vocabulary: dict[str, set[str]] = {}
    for code in ("A", "B", "C", "D"):
        dialect = DIALECTS[code]
        for table in (dialect.main, dialect.secondary, dialect.no_lead):
            for col in table.cols:
                for text in col.header:
                    if text:
                        vocabulary.setdefault(text, set()).add(DEV_ROLE_NAMES[col.role])
    return vocabulary


G_TRUE_ROLES = {"packs": "pack_count", "list": "list_price", "pre_total": "pre_discount_total"}
G_DISCOUNTS = (Decimal(5), Decimal(10), Decimal("12.5"), Decimal(15), Decimal(20))
G_PACKS = (12, 10, 6, 5, 4, 3, 2)


@dataclass
class Placement:
    slot: str
    sheet: str
    row: int
    line_no: str | None
    cells: dict[str, CellIR]
    currency: CurrencyCode
    currency_cue: CurrencyCue


@dataclass
class Rendered:
    sheets: list[SheetDraft] = field(default_factory=list)
    placements: dict[str, Placement] = field(default_factory=dict)
    negatives: list[GoldNegative] = field(default_factory=list)
    header_maps: list[HeaderMapEntry] = field(default_factory=list)
    empty_v: set[tuple[str, str]] = field(default_factory=set)
    line_counter: int = 0


def has_token(text: str) -> bool:
    return any(token in text for token in CURRENCY_TOKENS)


class SheetBuilder:
    """Writes one table-bearing sheet: title block, header block, rows, and labels."""

    def __init__(
        self,
        dialect: DialectDef,
        out: Rendered,
        doc_id: str,
        name: str,
        style: SheetStyle,
        state: str = "visible",
        title_extra: str | None = None,
    ) -> None:
        self.dialect, self.out, self.doc_id, self.style = dialect, out, doc_id, style
        self.draft = SheetDraft(name=name, state=state)
        out.sheets.append(self.draft)
        self.currency_ref: CellRef | None = None
        for row, col, text in dialect.title:
            if "{currency}" in text:
                text = text.format(currency=style.currency.value)
                cell = self.draft.put(text_cell(row, col, text))
                self.currency_ref = CellRef(doc_id=doc_id, sheet=name, cell=cell.ref)
            else:
                self.draft.put(text_cell(row, col, text))
        if title_extra is not None:
            first = dialect.title[0]
            self.draft.cells.pop((first[0], first[1]))
            self.draft.put(text_cell(first[0], first[1], f"{first[2]} – {title_extra}"))
        self.row = dialect.header_row
        self.cols: dict[str, int] = {}

    def ref(self, cell: CellIR) -> CellRef:
        return CellRef(doc_id=self.doc_id, sheet=self.draft.name, cell=cell.ref)

    def header(self, table: TableDef) -> None:
        origin_row, origin_col = self.row, self.dialect.first_col
        self.cols = {col.role: origin_col + i for i, col in enumerate(table.cols)}
        for i, col in enumerate(table.cols):
            for depth, text in enumerate(col.header):
                if text:
                    self.draft.put(text_cell(origin_row + depth, origin_col + i, text))
        for r0, c0, r1, c1 in table.merges:
            self.draft.merged.append(
                range_ref(origin_row + r0, origin_col + c0, origin_row + r1, origin_col + c1)
            )
        self.row = origin_row + table.header_rows

    def next_line_no(self) -> str:
        self.out.line_counter += self.dialect.line_step
        return str(self.out.line_counter)

    def label(self, kind: NegativeKind, text: str, amount: Decimal | None = None) -> GoldNegative:
        row = self.row
        self.row += 1
        col = self.cols.get("desc", self.dialect.first_col)
        cell = self.draft.put(text_cell(row, col, text))
        target = "pre_total" if "pre_total" in self.cols else "ext"
        if amount is not None and target in self.cols:
            self.draft.put(self.style.money.cell(row, self.cols[target], amount))
        negative = GoldNegative(kind=kind, anchor=self.ref(cell), description=text)
        self.out.negatives.append(negative)
        return negative

    def lead_cell(self, row: int, col: int, days: int) -> CellIR:
        weeks = days // 7
        style = self.dialect.lead
        if style == "days_int":
            return number_cell(row, col, days)
        if style == "weeks_int":
            return number_cell(row, col, weeks)
        if days == 0:
            return text_cell(row, col, "ex stock")
        if style == "wks":
            return text_cell(row, col, f"{weeks} wk" if weeks == 1 else f"{weeks} wks")
        if style == "weeks":
            return text_cell(row, col, f"{weeks} week" if weeks == 1 else f"{weeks} weeks")
        return text_cell(row, col, f"{days} days")

    def item(
        self,
        spec: ItemSpec,
        *,
        hidden: bool = False,
        numbered: bool = True,
        formula: str | None = None,
        g_draws: Draws | None = None,
    ) -> Placement:
        row = self.row
        self.row += 1
        if hidden:
            self.draft.hidden_rows.add(row)
        cols, money, put = self.cols, self.style.money, self.draft.put
        cells: dict[str, CellIR] = {}
        line_no = self.next_line_no() if numbered else None
        if line_no is not None and "line" in cols:
            cells["line"] = put(number_cell(row, cols["line"], int(line_no)))
        cells["sku"] = put(text_cell(row, cols["sku"], spec.sku))
        cells["desc"] = put(text_cell(row, cols["desc"], spec.description))
        if "packs" in cols:
            assert g_draws is not None
            self._g_values(spec, row, cells, g_draws)
        else:
            self._standard_values(spec, row, cells, money, formula)
        if "lead" in cols:
            if spec.lead_text is not None:
                cells["lead"] = put(text_cell(row, cols["lead"], spec.lead_text))
            elif spec.lead_days is not None:
                cells["lead"] = put(self.lead_cell(row, cols["lead"], spec.lead_days))
        placement = Placement(
            slot=spec.slot,
            sheet=self.draft.name,
            row=row,
            line_no=line_no,
            cells=cells,
            currency=self.style.currency,
            currency_cue=self.currency_cue(cells),
        )
        if not hidden and self.draft.state == "visible":
            self.out.placements[spec.slot] = placement
        return placement

    def _standard_values(
        self,
        spec: ItemSpec,
        row: int,
        cells: dict[str, CellIR],
        money: Money,
        formula: str | None,
    ) -> None:
        cols, put = self.cols, self.draft.put
        if spec.qty_text is not None:
            cells["qty"] = put(text_cell(row, cols["qty"], spec.qty_text))
        elif spec.qty is not None:
            cells["qty"] = put(number_cell(row, cols["qty"], spec.qty))
        cells["uom"] = put(text_cell(row, cols["uom"], self.dialect.uom.get(spec.uom, spec.uom)))
        if spec.price_text is not None:
            cells["price"] = put(text_cell(row, cols["price"], spec.price_text))
        elif spec.price is not None and spec.price_suffix is not None:
            text = f"{money.prefix}{money.digits(spec.price)}{money.suffix}{spec.price_suffix}"
            cells["price"] = put(text_cell(row, cols["price"], text))
        elif spec.price is not None:
            cells["price"] = put(money.cell(row, cols["price"], spec.price))
        if "per" in cols:
            if spec.per != 1 and self.dialect.code == "F":
                cells["per"] = put(text_cell(row, cols["per"], f"per {spec.per}"))
            else:
                cells["per"] = put(number_cell(row, cols["per"], spec.per))
        if "ext" not in cols:
            return
        if spec.extended_text is not None:
            cells["ext"] = put(text_cell(row, cols["ext"], spec.extended_text))
        elif spec.extended is not None and formula is not None:
            q, p = column_letters(cols["qty"]), column_letters(cols["price"])
            cached = spec.extended if formula == "cached" else None
            cell = put(formula_cell(row, cols["ext"], f"{q}{row}*{p}{row}", cached, money.fmt))
            if formula == "empty":
                self.out.empty_v.add((self.draft.name, cell.ref))
            cells["ext"] = cell
        elif spec.extended is not None:
            cells["ext"] = put(money.cell(row, cols["ext"], spec.extended))

    def _g_values(self, spec: ItemSpec, row: int, cells: dict[str, CellIR], d: Draws) -> None:
        """Dialect G: Qty counts packs, Units are base units, Price is list, Total is pre-net."""
        cols, put, fmt = self.cols, self.draft.put, self.style.money.fmt
        g = spec.gold
        qty, unit = g.values.get("quantity"), g.values.get("unit_price")
        size = 1
        if g.pack_size is not None:
            size = int(g.pack_size)
        elif isinstance(qty, Decimal) and not spec.amendable:
            divisors = [n for n in G_PACKS if qty % n == 0]
            size = d.choice(f"{spec.slot}/g_pack", divisors) if divisors else 1
        if spec.qty_text is not None or not isinstance(qty, Decimal):
            text = spec.qty_text or "as required"
            cells["packs"] = put(text_cell(row, cols["packs"], text))
            cells["qty"] = put(text_cell(row, cols["qty"], text))
        else:
            cells["packs"] = put(number_cell(row, cols["packs"], qty / size))
            cells["qty"] = put(number_cell(row, cols["qty"], qty))
        cells["uom"] = put(text_cell(row, cols["uom"], "M" if spec.uom == "M" else "EA"))
        discount = d.choice(f"{spec.slot}/g_discount", G_DISCOUNTS)
        reference = unit if isinstance(unit, Decimal) else spec.price
        if spec.price_text is not None or reference is None:
            for role in ("list", "price", "pre_total"):
                cells[role] = put(text_cell(row, cols[role], spec.price_text or "POA"))
        else:
            list_price = quantize_unit_price(reference / (1 - discount / 100))
            cells["list"] = put(number_cell(row, cols["list"], list_price, fmt))
            if isinstance(unit, Decimal):
                cells["price"] = put(number_cell(row, cols["price"], unit, fmt))
            else:
                cells["price"] = put(text_cell(row, cols["price"], "per agreement"))
            if isinstance(qty, Decimal):
                total = quantize_extended_price(qty * list_price)
                cells["pre_total"] = put(number_cell(row, cols["pre_total"], total, fmt))
                spec.extended = total
        g.derivations.pop("quantity", None)
        g.derivations.pop("unit_price", None)
        g.price_basis = None
        g.pack_size = Decimal(size) if size > 1 else None
        if isinstance(qty, Decimal) and isinstance(unit, Decimal):
            g.values["extended_price"] = quantize_extended_price(qty * unit)
            g.derivations["extended_price"] = DerivationKind.EXTENDED_FROM_QTY_UNIT

    def currency_cue(self, cells: dict[str, CellIR]) -> CurrencyCue:
        for role in ("price", "ext", "pre_total", "list"):
            cell = cells.get(role)
            if cell is not None and cell.kind == "text" and has_token(cell.lexical or ""):
                return CurrencyCue(kind="cell_token", ref=self.ref(cell))
        for role in ("price", "ext", "pre_total", "list"):
            cell = cells.get(role)
            if cell is not None and cell.kind == "number" and has_token(cell.format_code or ""):
                return CurrencyCue(kind="format_code", ref=self.ref(cell))
        assert self.currency_ref is not None
        return CurrencyCue(kind="context_cell", ref=self.currency_ref)

    def g_header_maps(self) -> list[HeaderMapEntry]:
        vocabulary = dev_header_vocabulary()
        entries = []
        for col in self.dialect.main.cols:
            header = col.header[0]
            true_role = G_TRUE_ROLES.get(col.role)
            if true_role is None or header not in vocabulary:
                continue
            for dev_role in sorted(vocabulary[header]):
                entries.append(
                    HeaderMapEntry(
                        sheet=self.draft.name,
                        column=column_letters(self.cols[col.role]),
                        header=header,
                        dev_role=dev_role,
                        true_role=true_role,
                    )
                )
        return entries


def stated_sum(specs: Sequence[ItemSpec]) -> Decimal:
    return sum((s.extended for s in specs if s.extended is not None), Decimal(0))
