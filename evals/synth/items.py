"""Line-item recipes: one builder per stratum (SPEC §6.1).

A builder turns ``(draws, slot, sub-stratum)`` into an `ItemSpec`: what the
row says (dialect-neutral) and what gold says. All money is exact `Decimal`;
written prices are chosen so every gold derivation is exact at its quantum.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from doc_extract_eval.domain.canonical import quantize_extended_price, quantize_unit_price
from doc_extract_eval.domain.enums import AbstainReason, BaseUom, DerivationKind
from doc_extract_eval.domain.models import LineField

from .gold import Stratum
from .rng import Draws
from .vocab import DIMENSIONS, PRODUCTS, QUALIFIERS, SKU_PREFIXES, TYPE_LETTERS, Product

TableKind = Literal["main", "secondary", "no_lead"]
FormulaForm = Literal["absent", "empty", "cached"]
PACK_SIZES = (6, 10, 12, 20, 25, 50)
BASIS_N = (10, 25, 50, 200)
_TOKEN = re.compile(r"[a-z0-9]+")


def tokens(text: str) -> frozenset[str]:
    return frozenset(_TOKEN.findall(text.casefold()))


def jaccard(a: str, b: str) -> Decimal:
    left, right = tokens(a), tokens(b)
    if not left and not right:
        return Decimal(1)
    return Decimal(len(left & right)) / Decimal(len(left | right))


@dataclass
class GoldDraft:
    values: dict[LineField, object]
    derivations: dict[LineField, DerivationKind] = field(default_factory=dict)
    null_reasons: dict[LineField, AbstainReason] = field(default_factory=dict)
    pack_size: Decimal | None = None
    price_basis: Decimal | None = None
    context_cue: str | None = None

    def null(self, name: LineField, reason: AbstainReason) -> None:
        self.values[name] = None
        self.derivations.pop(name, None)
        self.null_reasons[name] = reason


@dataclass
class ItemSpec:
    """One item row: the dialect-neutral content and its gold."""

    slot: str
    stratum: Stratum
    sub: str | None
    product: Product
    sku: str
    description: str
    qty: Decimal | None
    uom: str  # EA, PAIR, M (spelled per dialect) or a literal pack string
    price: Decimal | None
    extended: Decimal | None
    lead_days: int | None
    gold: GoldDraft
    table: TableKind = "main"
    qty_text: str | None = None
    price_suffix: str | None = None  # "/C", "/M", " per 50"
    price_text: str | None = None  # "POA", "on request"
    extended_text: str | None = None
    lead_text: str | None = None  # "TBD"
    per: int = 1
    formula: FormulaForm | None = None
    section_note: str | None = None
    amendable: bool = False
    modifiers: tuple[str, ...] = ()


class ItemContext:
    """Per-package uniqueness of SKUs and descriptions, and product assignment."""

    def __init__(self, draws: Draws, sku_format: str) -> None:
        self.d = draws
        self.sku_format = sku_format
        self.skus: set[str] = set()
        self.descriptions: set[str] = set()
        self._cursor: dict[str, int] = {}

    def product(self, kind: str) -> Product:
        pool = [p for p in PRODUCTS if p.kind == kind]
        order = self.d.ordering(f"products/{kind}", [p.noun for p in pool])
        n = self._cursor.get(kind, 0)
        self._cursor[kind] = n + 1
        noun = order[n % len(order)]
        return next(p for p in pool if p.noun == noun)

    def sku(self, slot: str) -> str:
        for attempt in range(100):
            path = f"{slot}/sku/{attempt}"
            prefix = self.d.choice(f"{path}/prefix", SKU_PREFIXES)
            number = self.d.integer(f"{path}/number", 1000, 99999)
            letter = self.d.choice(f"{path}/letter", TYPE_LETTERS)
            value = self.sku_format.format(p=prefix, n=number, n4=number % 10000, L=letter)
            if value not in self.skus:
                self.skus.add(value)
                return value
        raise RuntimeError(f"no unique SKU for {slot}")

    def description(self, slot: str, product: Product, suffix: str = "") -> str:
        for attempt in range(100):
            path = f"{slot}/description/{attempt}"
            qualifier = self.d.choice(f"{path}/qualifier", QUALIFIERS)
            if product.kind == "dimensioned":
                body = f"{qualifier} {product.noun} {self.d.choice(f'{path}/dim', DIMENSIONS)}"
            else:
                body = (
                    f"{qualifier} {product.noun} type {self.d.choice(f'{path}/type', TYPE_LETTERS)}"
                )
            value = body + suffix
            if all(jaccard(value, other) < Decimal("0.8") for other in self.descriptions):
                self.descriptions.add(value)
                return value
        raise RuntimeError(f"no distinct description for {slot}")


def _lead(d: Draws, slot: str) -> int:
    return 7 * d.integer(f"{slot}/lead_weeks", 0, 8)


def _base(
    ctx: ItemContext,
    slot: str,
    stratum: Stratum,
    sub: str | None,
    kind: str = "each",
    suffix: str = "",
) -> ItemSpec:
    """A plain priced line: qty × unit = extended exactly, base UoM, lead time in days."""
    d = ctx.d
    product = ctx.product(kind)
    qty = Decimal(d.integer(f"{slot}/qty", 1, 240))
    unit = d.money(f"{slot}/unit", product.low, product.high)
    extended = qty * unit
    uom = "PAIR" if product.kind == "pair" else "M" if product.kind == "length" else "EA"
    lead = _lead(d, slot)
    gold = GoldDraft(
        values={
            "quantity": qty,
            "uom": BaseUom(uom),
            "unit_price": unit,
            "extended_price": extended,
            "lead_time_days": lead,
        }
    )
    spec = ItemSpec(
        slot=slot,
        stratum=stratum,
        sub=sub,
        product=product,
        sku=ctx.sku(slot),
        description=ctx.description(slot, product, suffix),
        qty=qty,
        uom=uom,
        price=unit,
        extended=extended,
        lead_days=lead,
        gold=gold,
    )
    spec.gold.values["sku"] = spec.sku
    spec.gold.values["description"] = spec.description
    return spec


def clean(ctx: ItemContext, slot: str, sub: str | None) -> ItemSpec:
    return _base(ctx, slot, "clean", None)


def dialect_headers(ctx: ItemContext, slot: str, sub: str | None) -> ItemSpec:
    spec = _base(ctx, slot, "dialect_headers", None)
    spec.table = "secondary"
    return spec


def amendable(ctx: ItemContext, slot: str, sub: str | None) -> ItemSpec:
    """The base line of a cross-document amendment: no pack, price basis 1, no formula."""
    spec = _base(ctx, slot, "cross_doc_amendment", sub)
    spec.amendable = True
    return spec


def _pack(ctx: ItemContext, slot: str, sub: str) -> ItemSpec:
    d = ctx.d
    spec = _base(ctx, slot, "uom_pack_price_basis", sub)
    size = d.choice(f"{slot}/pack_size", PACK_SIZES)
    packs = Decimal(d.integer(f"{slot}/packs", 1, 40))
    unit = spec.price
    assert unit is not None
    pack_price = unit * size
    spec.qty, spec.price, spec.extended = packs, pack_price, packs * pack_price
    base_uom = "EA"
    if sub == "pack_box":
        spec.uom = f"BX ({size} EA)"
    elif sub == "pack_in_description":
        spec.uom = "PK"
        spec.description = f"{spec.description}, pack of {size} pcs"
    else:  # combined_string
        spec.qty_text = f"{packs} BX ({size} EA/BX)"
        spec.uom = "BX"
    g = spec.gold
    g.values.update(
        {
            "quantity": packs * size,
            "uom": BaseUom(base_uom),
            "unit_price": unit,
            "extended_price": packs * pack_price,
            "description": spec.description,
        }
    )
    g.derivations["quantity"] = DerivationKind.PACK_CONVERSION
    g.derivations["unit_price"] = DerivationKind.PACK_CONVERSION
    g.pack_size = Decimal(size)
    return spec


def _basis(ctx: ItemContext, slot: str, sub: str) -> ItemSpec:
    d = ctx.d
    spec = _base(ctx, slot, "uom_pack_price_basis", sub, kind="small")
    qty = Decimal(d.integer(f"{slot}/basis_qty", 2, 60) * 100)
    if sub == "per_c":
        basis = 100
        price = d.money(f"{slot}/basis_price", "1.00", "19.00")
        spec.price_suffix = "/C"
    elif sub == "per_m_thousand":
        basis = 1000
        price = d.money(f"{slot}/basis_price", "10.00", "190.00", step="0.10")
        spec.price_suffix = "/M"
    elif sub == "per_n":
        basis = d.choice(f"{slot}/basis_n", BASIS_N)
        price = d.money(f"{slot}/basis_price", "1.00", "40.00")
        spec.price_suffix = f" per {basis}"
    else:  # price_unit_column
        basis = d.choice(f"{slot}/basis_col", (100, 1000))
        price = d.money(f"{slot}/basis_price", "1.00", "90.00", step="0.10")
        spec.per = basis
    unit = quantize_unit_price(price / basis)
    extended = quantize_extended_price(qty * price / basis)
    spec.qty, spec.price, spec.extended = qty, price, extended
    g = spec.gold
    g.values.update({"quantity": qty, "unit_price": unit, "extended_price": extended})
    g.derivations["unit_price"] = DerivationKind.PRICE_BASIS
    g.price_basis = Decimal(basis)
    return spec


def uom_pack_price_basis(ctx: ItemContext, slot: str, sub: str | None) -> ItemSpec:
    assert sub is not None
    if sub in {"pack_box", "pack_in_description", "combined_string"}:
        return _pack(ctx, slot, sub)
    return _basis(ctx, slot, sub)


def ambiguous_measure(ctx: ItemContext, slot: str, sub: str | None) -> ItemSpec:
    d = ctx.d
    if sub == "m_meters":
        spec = _base(ctx, slot, "ambiguous_measure", sub, kind="length", suffix=", cut to length")
        spec.gold.context_cue = "description_cut_to_length"
        return spec
    if sub == "m_per_thousand":
        spec = _base(ctx, slot, "ambiguous_measure", sub, kind="small")
        qty = Decimal(d.integer(f"{slot}/thousands", 2, 40) * 500)
        price = d.money(f"{slot}/per_thousand", "8.00", "120.00", step="0.10")
        extended = qty * price / 1000
        spec.qty, spec.uom, spec.price, spec.extended = qty, "M", price, extended
        g = spec.gold
        g.values.update({"quantity": qty, "uom": BaseUom.EA, "unit_price": price / 1000})
        g.values["extended_price"] = extended
        g.derivations["unit_price"] = DerivationKind.PRICE_BASIS
        g.price_basis = Decimal(1000)
        g.context_cue = "arithmetic_per_thousand"
        return spec
    spec = _base(ctx, slot, "ambiguous_measure", sub, kind="dimensioned")
    spec.gold.context_cue = "uom_column_each"
    return spec


def unanswerable_explicit(ctx: ItemContext, slot: str, sub: str | None) -> ItemSpec:
    spec = _base(ctx, slot, "unanswerable_explicit", sub)
    g = spec.gold
    if sub == "tbd":
        spec.lead_days, spec.lead_text = None, "TBD"
        g.null("lead_time_days", AbstainReason.EXPLICIT_UNANSWERABLE)
        return spec
    text = "POA" if sub == "poa" else "on request"
    spec.price, spec.extended = None, None
    spec.price_text = spec.extended_text = text
    g.null("unit_price", AbstainReason.EXPLICIT_UNANSWERABLE)
    g.null("extended_price", AbstainReason.EXPLICIT_UNANSWERABLE)
    return spec


def unanswerable_implicit(ctx: ItemContext, slot: str, sub: str | None) -> ItemSpec:
    if sub == "list_price_discount_per_agreement":
        spec = _base(
            ctx, slot, "unanswerable_implicit", sub, suffix=" (list price, discount per agreement)"
        )
        spec.gold.null("unit_price", AbstainReason.NOT_IN_SOURCE)
        spec.gold.null("extended_price", AbstainReason.NOT_IN_SOURCE)
        return spec
    spec = _base(ctx, slot, "unanswerable_implicit", sub)
    g = spec.gold
    if sub == "missing_lead_time_column":
        spec.table = "no_lead"
        spec.lead_days = None
        g.null("lead_time_days", AbstainReason.NOT_IN_SOURCE)
    elif sub == "header_cell_uom_conflict":
        spec.section_note = "Quantities in this section are in boxes"
        g.null("uom", AbstainReason.AMBIGUOUS_SOURCE)
    else:  # qty_as_required
        spec.qty, spec.qty_text = None, "as required"
        spec.extended = None
        g.null("quantity", AbstainReason.NOT_IN_SOURCE)
        g.null("extended_price", AbstainReason.NOT_IN_SOURCE)
    return spec


Builder = Callable[[ItemContext, str, str | None], ItemSpec]

# The stratum registry. Adding a stratum adds an entry; existing recipes never change.
STRATUM_BUILDERS: dict[str, Builder] = {
    "clean": clean,
    "dialect_headers": dialect_headers,
    "uom_pack_price_basis": uom_pack_price_basis,
    "ambiguous_measure": ambiguous_measure,
    "cross_doc_amendment": amendable,
    "unanswerable_explicit": unanswerable_explicit,
    "unanswerable_implicit": unanswerable_implicit,
}
