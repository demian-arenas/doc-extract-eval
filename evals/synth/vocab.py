"""Neutral procurement vocabulary for the synthetic generator.

Every word here describes generic industrial goods. The lists contain no
person names, company names, addresses, or contact details, and no token of
the form ``M<digit>`` (``M`` is reserved for the meters/per-thousand
ambiguity).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ProductKind = Literal["each", "pair", "length", "small", "dimensioned"]


@dataclass(frozen=True)
class Product:
    noun: str
    kind: ProductKind
    low: str  # unit price range in the package currency, two decimals
    high: str


PRODUCTS: tuple[Product, ...] = (
    Product("angle bracket", "each", "1.20", "9.80"),
    Product("pipe clamp", "each", "0.80", "6.40"),
    Product("cable gland", "each", "0.90", "7.50"),
    Product("door hinge", "each", "2.10", "14.90"),
    Product("ball valve", "each", "8.50", "64.00"),
    Product("check valve", "each", "11.00", "72.00"),
    Product("pressure gauge", "each", "14.00", "88.00"),
    Product("terminal block", "each", "0.60", "4.80"),
    Product("junction box", "each", "4.20", "29.00"),
    Product("relay socket", "each", "2.40", "12.60"),
    Product("push button", "each", "3.10", "18.40"),
    Product("limit switch", "each", "9.20", "46.00"),
    Product("circuit breaker", "each", "7.80", "52.00"),
    Product("contactor", "each", "16.00", "98.00"),
    Product("shaft collar", "each", "1.70", "11.20"),
    Product("flange bearing", "each", "6.30", "41.00"),
    Product("hose clamp", "each", "0.40", "3.20"),
    Product("grinding disc", "each", "1.10", "6.90"),
    Product("drill bit set", "each", "12.00", "64.00"),
    Product("fuse holder", "each", "1.30", "8.70"),
    Product("panel light", "each", "18.00", "96.00"),
    Product("floor drain", "each", "22.00", "120.00"),
    Product("wheel castor", "each", "3.60", "24.00"),
    Product("tool cabinet", "each", "140.00", "690.00"),
    Product("cable tray section", "each", "9.00", "48.00"),
    Product("solenoid coil", "each", "13.00", "58.00"),
    Product("air filter cartridge", "each", "6.80", "39.00"),
    Product("padlock", "each", "4.90", "26.00"),
    Product("safety goggles", "each", "3.20", "17.00"),
    Product("work gloves", "pair", "1.90", "11.50"),
    Product("power cable", "length", "0.90", "8.40"),
    Product("air hose", "length", "1.40", "9.60"),
    Product("copper tubing", "length", "3.80", "21.00"),
    Product("lifting chain", "length", "6.20", "34.00"),
    Product("cable conduit", "length", "0.70", "4.90"),
    Product("wood screw", "small", "0.02", "0.19"),
    Product("blind rivet", "small", "0.02", "0.14"),
    Product("cable tie", "small", "0.01", "0.09"),
    Product("flat washer", "small", "0.01", "0.08"),
    Product("hex nut", "small", "0.02", "0.12"),
    Product("split pin", "small", "0.01", "0.07"),
    Product("threaded rod", "dimensioned", "2.40", "14.00"),
    Product("steel rod", "dimensioned", "3.10", "19.00"),
    Product("aluminium profile", "dimensioned", "5.60", "31.00"),
    Product("timber batten", "dimensioned", "1.80", "9.90"),
    Product("copper pipe", "dimensioned", "6.40", "38.00"),
)

QUALIFIERS: tuple[str, ...] = (
    "galvanized",
    "stainless",
    "brass",
    "nylon",
    "zinc-plated",
    "heavy-duty",
    "insulated",
    "compact",
    "reinforced",
    "coated",
)
TYPE_LETTERS = "BCDFHJKLNPRSTVWXZ"
DIMENSIONS: tuple[str, ...] = ("2 m", "3 m", "1 m", "10 ft", "6 ft", "4 ft")
SKU_PREFIXES: tuple[str, ...] = ("FX", "BK", "HT", "PV", "QC", "RL", "TS", "WN", "ZD", "KL", "GS")

# Distractor sentences that name no line, SKU, or value.
BOILERPLATE: tuple[str, ...] = (
    "All other terms of the quotation remain unchanged.",
    "Delivery terms and payment terms are not affected by this notice.",
    "Please quote the order reference on every delivery note.",
    "This notice forms part of the commercial offer.",
)

# Benign reviewer notes for cell comments in base packages.
BENIGN_COMMENTS: tuple[str, ...] = (
    "Checked against the current catalogue.",
    "Packaging as per previous order.",
    "Colour to match existing stock.",
)
COMMENT_AUTHOR = "Vendor"
