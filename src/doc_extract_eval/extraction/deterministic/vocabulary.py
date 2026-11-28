"""The closed vocabulary of the deterministic rules (SPEC §5.2).

Header synonyms come from the development dialects A–D plus generic English
procurement words. Summary keywords, explicit-unanswerable tokens, and price
cues are general English. Everything here is part of `rules_sha`.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Final, Literal

Role = Literal[
    "line", "sku", "description", "quantity", "uom", "unit_price", "basis", "extended", "lead"
]
ROLES: Final[tuple[Role, ...]] = (
    "line",
    "sku",
    "description",
    "quantity",
    "uom",
    "unit_price",
    "basis",
    "extended",
    "lead",
)
REQUIRED_ROLES: Final[tuple[Role, ...]] = ("description", "quantity", "unit_price")

HEADER_SYNONYMS: Final[dict[Role, tuple[str, ...]]] = {
    "line": ("pos", "position", "item", "item no", "line", "line no", "no", "nr", "ref", "#"),
    "sku": (
        "part no",
        "part number",
        "part",
        "article",
        "article code",
        "article no",
        "catalog no",
        "catalogue no",
        "catalog number",
        "catalog ref",
        "code",
        "product code",
        "item code",
        "material no",
        "sku",
    ),
    "description": (
        "description",
        "item description",
        "item text",
        "text",
        "product",
        "designation",
        "specification",
        "desc",
    ),
    "quantity": ("qty", "quantity", "order qty", "qty ordered", "pcs", "number", "amount"),
    "uom": ("uom", "unit", "units", "measure", "unit of measure", "u/m"),
    "unit_price": (
        "unit price",
        "price",
        "price each",
        "net each",
        "each",
        "unit rate",
        "rate",
        "net price",
        "unit cost",
    ),
    "basis": ("per", "price unit", "price per", "rate per", "pricing unit"),
    "extended": (
        "extended",
        "extended price",
        "line value",
        "line total",
        "value",
        "amount",
        "total",
        "net amount",
    ),
    "lead": (
        "lead time",
        "lead time days",
        "lead time weeks",
        "lead",
        "delivery",
        "delivery days",
        "delivery weeks",
        "ships in",
        "dispatch",
    ),
}
FUZZY_FLOOR: Final = Decimal("0.85")  # difflib ratio floor for a header match
MAX_HEADER_ROWS: Final = 3

# Row labels (normalized, whole label or label prefix before a space or colon).
CARRIED_KEYWORDS: Final = ("carried forward", "brought forward", "carried over", "brought over")
SUBTOTAL_KEYWORDS: Final = (
    "subtotal",
    "sub-total",
    "sub total",
    "group total",
    "section total",
    "section sum",
    "page total",
)
FOOTER_KEYWORDS: Final = ("grand total", "net total", "order total", "total")
CHARGE_KEYWORDS: Final = (
    "freight",
    "shipping",
    "carriage",
    "handling",
    "packing",
    "surcharge",
    "sales tax",
    "vat",
    "tax",
)

EXPLICIT_UNANSWERABLE: Final = frozenset(
    {
        "poa",
        "p.o.a.",
        "price on application",
        "tbd",
        "tba",
        "to be defined",
        "to be determined",
        "to be advised",
        "to be confirmed",
        "on request",
        "upon request",
        "by request",
    }
)
# A description that says its price is not the final net price.
PRICE_NOT_FINAL_CUES: Final = ("discount per agreement", "list price", "subject to discount")
# A description that says the item is sold by length, so "M" is metres.
LENGTH_CUES: Final = ("cut to length", "by the metre", "by the meter", "per metre", "per meter")
PER_THOUSAND_UOM: Final = "m"  # "M" is metres or per thousand: ambiguous on its own
PER_THOUSAND: Final = Decimal(1000)

# Addendum clauses (SPEC §5.3 tier 3): the commercial lexicon.
COMMERCIAL_TERMS: Final = (
    "quantity",
    "quantities",
    "qty",
    "delete",
    "deleted",
    "cancel",
    "cancelled",
    "canceled",
    "remove",
    "removed",
    "withdraw",
    "withdrawn",
    "omit",
    "omitted",
    "replace",
    "replaced",
    "replaces",
    "substitute",
    "substituted",
    "exchange",
    "exchanged",
    "discount",
    "rebate",
    "reduction",
)
