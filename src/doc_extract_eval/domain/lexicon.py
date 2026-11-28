"""Versioned general-domain tables and readers (SPEC §5.7).

The citation verifier reads cells and clauses through these tables, and the
deterministic rules build their evidence through the same tables, so a
deterministic claim verifies by construction. The tables are closed and
general: common English unit words and UN/ECE Rec 20 codes, the currency token
table of §5.7, lead-time units, price bases, and pack expressions. None of them
is fit to a generator dialect.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal

from .enums import BaseUom, CurrencyCode

TABLES_VERSION = "1.0.0"
DecimalSeparator = Literal[".", ","]


def norm(text: str) -> str:
    """NFKC, whitespace collapse, and casefold."""
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


# --- Currency -------------------------------------------------------------------------------------

CURRENCY_TOKENS: dict[str, CurrencyCode] = {
    "us$": CurrencyCode.USD,
    "usd": CurrencyCode.USD,
    "$": CurrencyCode.USD,
    "€": CurrencyCode.EUR,
    "eur": CurrencyCode.EUR,
    "£": CurrencyCode.GBP,
    "gbp": CurrencyCode.GBP,
    "chf": CurrencyCode.CHF,
    "fr.": CurrencyCode.CHF,
    "c$": CurrencyCode.CAD,
    "cad": CurrencyCode.CAD,
}
_CURRENCY_RE = re.compile(r"(?<![a-z0-9])(us\$|c\$|usd|eur|gbp|chf|cad|fr\.)(?![a-z])|(\$|€|£)")


def currency_tokens(text: str) -> list[tuple[int, int, CurrencyCode]]:
    """Currency tokens of normalized ``text``, longest match first, left to right."""
    return [(m.start(), m.end(), CURRENCY_TOKENS[m.group(0)]) for m in _CURRENCY_RE.finditer(text)]


def read_currency(lexical: str) -> CurrencyCode | None:
    """The single currency a cell's text names, if exactly one is named."""
    codes = {code for _, _, code in currency_tokens(norm(lexical))}
    return codes.pop() if len(codes) == 1 else None


_FORMAT_PARTS = re.compile(r"\[\$([^\]\-]*)(?:-[0-9A-Fa-f]+)?\]|\"([^\"]*)\"|\\(.)|([$€£])")


def format_code_currency(format_code: str | None) -> CurrencyCode | None:
    """The currency of a number format's currency section (``[$€-407]``, ``"$"#,##0.00``)."""
    if not format_code:
        return None
    codes: set[CurrencyCode] = set()
    for match in _FORMAT_PARTS.finditer(format_code):
        literal = next(group for group in match.groups() if group is not None)
        codes |= {code for _, _, code in currency_tokens(norm(literal))}
    return codes.pop() if len(codes) == 1 else None


# --- Units of measure -----------------------------------------------------------------------------

_UOM_WORDS: dict[BaseUom, tuple[str, ...]] = {
    BaseUom.EA: ("ea", "each", "pc", "pcs", "piece", "pieces", "h87", "c62"),
    BaseUom.PAIR: ("pair", "pairs", "pr", "prs"),
    BaseUom.SET: ("set", "sets"),
    BaseUom.M: ("m", "meter", "meters", "metre", "metres", "mtr"),
    BaseUom.MM: ("mm", "millimeter", "millimeters", "millimetre", "millimetres", "mmt"),
    BaseUom.FT: ("ft", "foot", "feet", "fot"),
    BaseUom.IN: ("in", "inch", "inches", "inh"),
    BaseUom.M2: ("m2", "sq m", "sqm", "square meter", "square meters", "square metre", "mtk"),
    BaseUom.KG: ("kg", "kgs", "kilogram", "kilograms", "kgm"),
    BaseUom.G: ("g", "gram", "grams", "grm"),
    BaseUom.LB: ("lb", "lbs", "pound", "pounds", "lbr"),
    BaseUom.L: ("l", "liter", "liters", "litre", "litres", "ltr"),
    BaseUom.ML: ("ml", "milliliter", "milliliters", "millilitre", "millilitres", "mlt"),
    BaseUom.HR: ("h", "hr", "hrs", "hour", "hours", "hur"),
}
UOM_SYNONYMS: dict[str, BaseUom] = {
    word: uom for uom, words in _UOM_WORDS.items() for word in words
}
# A bare English word that is also a unit only counts when it is a whole cell.
_CONTEXT_UOM_EXCLUDED = frozenset({"in"})

PACK_WORDS = frozenset(
    {
        "bx", "box", "boxes", "pk", "pck", "pack", "packs", "pkt", "packet", "packets",
        "cs", "case", "cases", "ct", "ctn", "carton", "cartons", "rl", "roll", "rolls",
        "bag", "bags", "bdl", "bundle", "bundles", "drum", "drums", "pail", "pails",
    }
)  # fmt: skip


@dataclass(frozen=True)
class Pack:
    """A pack expression: ``count`` packs of ``size`` inner units."""

    start: int
    end: int
    count: Decimal | None
    size: Decimal
    unit: BaseUom | None


_NUM = r"\d+(?:\.\d+)?"
_PACK_PAREN = re.compile(
    rf"(?<![\w.])(?:(?P<count>{_NUM})\s+)?(?P<pack>[a-z]+)\s*\(\s*(?P<size>\d+)\s*"
    r"(?P<unit>[a-z][a-z0-9]*)(?:\s*/\s*(?P<per>[a-z]+))?\s*\)"
)
_PACK_OF = re.compile(r"(?<![\w])(?P<pack>[a-z]+) of (?P<size>\d+)(?:\s+(?P<unit>[a-z][a-z0-9]*))?")
_PACK_SLASH = re.compile(
    r"(?<![\w.])(?P<size>\d+)\s*(?P<unit>[a-z][a-z0-9]*)\s*/\s*(?P<pack>[a-z]+)\b"
)


def find_packs(text: str) -> list[Pack]:
    """Pack expressions in normalized ``text`` (``bx (10 ea)``, ``pack of 12 pcs``, ...)."""
    found: list[Pack] = []
    taken: list[tuple[int, int]] = []
    for pattern in (_PACK_PAREN, _PACK_OF, _PACK_SLASH):
        for m in pattern.finditer(text):
            if any(m.start() < end and start < m.end() for start, end in taken):
                continue
            groups = m.groupdict()
            if groups["pack"] not in PACK_WORDS or groups.get("per") not in (None, groups["pack"]):
                continue
            unit_word = groups.get("unit")
            unit = UOM_SYNONYMS.get(unit_word) if unit_word else None
            if unit_word and unit is None:
                continue
            count = groups.get("count")
            found.append(
                Pack(
                    m.start(),
                    m.end(),
                    Decimal(count) if count else None,
                    Decimal(groups["size"]),
                    unit,
                )
            )
            taken.append((m.start(), m.end()))
    return sorted(found, key=lambda pack: pack.start)


def read_uom(lexical: str) -> BaseUom | None:
    """A whole-cell unit word, or the inner unit of the cell's single pack expression."""
    text = norm(lexical)
    if text in UOM_SYNONYMS:
        return UOM_SYNONYMS[text]
    packs = find_packs(text)
    return packs[0].unit if len(packs) == 1 else None


def read_pack_size(lexical: str) -> Decimal | None:
    packs = find_packs(norm(lexical))
    return packs[0].size if len(packs) == 1 and packs[0].size > 0 else None


def read_pack_count(lexical: str) -> Decimal | None:
    """The pack count of a combined cell such as ``18 BX (10 EA/BX)``."""
    text = norm(lexical)
    packs = find_packs(text)
    if (
        len(packs) == 1
        and packs[0].count is not None
        and (packs[0].start, packs[0].end) == (0, len(text))
    ):
        return packs[0].count
    return None


# --- Numbers --------------------------------------------------------------------------------------

_DOT_NUMBER = re.compile(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_COMMA_NUMBER = re.compile(r"-?(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d+)?")
_COMMA_VOTE = re.compile(r"-?(?:\d{1,3}(?:\.\d{3})+,\d+|\d+,\d{1,2})")
_DOT_VOTE = re.compile(r"-?(?:\d{1,3}(?:,\d{3})+\.\d+|\d+\.\d{1,2})")


def _strip_currency(text: str) -> str | None:
    """Remove at most one leading or trailing currency token; None if more remain."""
    tokens = currency_tokens(text)
    if not tokens:
        return text
    if len(tokens) > 1:
        return None
    start, end, _ = tokens[0]
    if start == 0:
        return text[end:].strip()
    if end == len(text):
        return text[:start].strip()
    return None


def parse_locale_number(text: str, separator: DecimalSeparator) -> Decimal | None:
    """Parse normalized ``text`` as one whole number in a locale (thousands separators allowed)."""
    body = _strip_currency(text)
    if body is None:
        return None
    pattern = _DOT_NUMBER if separator == "." else _COMMA_NUMBER
    if not pattern.fullmatch(body):
        return None
    if separator == ".":
        canonical = body.replace(",", "")
    else:
        canonical = body.replace(".", "").replace(",", ".")
    try:
        return Decimal(canonical)
    except InvalidOperation:
        return None


def read_number(lexical: str, kind: str, separator: DecimalSeparator) -> Decimal | None:
    """A cell's whole normalized lexical as a number; numeric cells are already canonical."""
    if kind == "number":
        return Decimal(lexical)
    if kind != "text":
        return None
    return parse_locale_number(norm(lexical), separator)


def detect_separator(lexicals: Iterable[str]) -> DecimalSeparator:
    """The decimal separator a set of text cells uses, by majority vote (default ``.``)."""
    comma = dot = 0
    for lexical in lexicals:
        body = _strip_currency(norm(lexical))
        if body is None:
            continue
        if _COMMA_VOTE.fullmatch(body):
            comma += 1
        elif _DOT_VOTE.fullmatch(body):
            dot += 1
    return "," if comma > dot else "."


# --- Price basis ----------------------------------------------------------------------------------

_BASIS_WORDS: dict[str, Decimal] = {
    "c": Decimal(100),
    "m": Decimal(1000),
    "/c": Decimal(100),
    "/m": Decimal(1000),
    "per c": Decimal(100),
    "per m": Decimal(1000),
    "per hundred": Decimal(100),
    "per thousand": Decimal(1000),
}
_PER_N = re.compile(r"per (\d+)")
_PRICE_WITH_BASIS = re.compile(
    r"(?P<price>.+?)\s*(?P<basis>/\s*[cm]|per (?:\d+|c|m|hundred|thousand))"
)


def _basis_word(text: str) -> Decimal | None:
    text = text.replace("/ ", "/")
    if text in _BASIS_WORDS:
        return _BASIS_WORDS[text]
    m = _PER_N.fullmatch(text)
    return Decimal(m.group(1)) if m else None


def read_basis(lexical: str, kind: str, separator: DecimalSeparator) -> Decimal | None:
    """A price basis: a positive number cell, ``C``/``M``, ``per N``, or a price-with-basis cell."""
    text = norm(lexical)
    value = read_number(lexical, kind, separator)
    if value is None:
        value = _basis_word(text)
    if value is None and kind == "text":
        m = _PRICE_WITH_BASIS.fullmatch(text)
        if m and parse_locale_number(m.group("price"), separator) is not None:
            value = _basis_word(m.group("basis"))
    return value if value is not None and value > 0 else None


def read_price(lexical: str, kind: str, separator: DecimalSeparator) -> Decimal | None:
    """A price: the whole cell as a number, or the price part of ``16.62/C`` or ``21.99 per 200``.

    The basis suffix must be a known price basis.
    """
    value = read_number(lexical, kind, separator)
    if value is not None or kind != "text":
        return value
    m = _PRICE_WITH_BASIS.fullmatch(norm(lexical))
    if m is None or _basis_word(m.group("basis")) is None:
        return None
    return parse_locale_number(m.group("price"), separator)


# --- Lead time ------------------------------------------------------------------------------------

LeadUnit = Literal["days", "weeks"]
LEAD_UNITS: dict[str, LeadUnit] = {
    "day": "days",
    "days": "days",
    "week": "weeks",
    "weeks": "weeks",
    "wk": "weeks",
    "wks": "weeks",
}
_LEAD_DAYS = re.compile(r"(\d+)(?:\s*(?:d|day|days))?")
_LEAD_WEEKS = re.compile(r"(\d+)\s*(?:wk|wks|week|weeks)")
_STOCK = frozenset({"ex stock", "from stock"})


def read_lead_days(lexical: str, kind: str, context_unit: LeadUnit | None) -> int | None:
    """``N``, ``N d``, ``N day(s)`` → N; ``N wk(s)``/``N week(s)`` → 7N; ``ex stock`` → 0.

    A bare integer is days unless a context cell names weeks.
    """
    text = norm(lexical)
    if kind == "number":
        number = Decimal(lexical)
        if number != number.to_integral_value() or number < 0:
            return None
        return int(number) * (7 if context_unit == "weeks" else 1)
    if text in _STOCK:
        return 0
    if m := _LEAD_WEEKS.fullmatch(text):
        return 7 * int(m.group(1))
    if m := _LEAD_DAYS.fullmatch(text):
        bare = m.group(0) == m.group(1)
        return int(m.group(1)) * (7 if bare and context_unit == "weeks" else 1)
    return None


# --- Context cells --------------------------------------------------------------------------------

ContextKind = Literal["currency", "uom", "lead_unit", "basis"]


@dataclass(frozen=True)
class ContextToken:
    kind: ContextKind
    currency: CurrencyCode | None = None
    uom: BaseUom | None = None
    lead_unit: LeadUnit | None = None
    basis: Decimal | None = None


_WORD_TOKENS = sorted(
    {w for w in UOM_SYNONYMS if w not in _CONTEXT_UOM_EXCLUDED} | set(LEAD_UNITS),
    key=len,
    reverse=True,
)
_CONTEXT_WORD = re.compile(
    r"(?<![a-z0-9])(per (?:\d+|c|m|hundred|thousand)|/\s*[cm]|"
    + "|".join(re.escape(word) for word in _WORD_TOKENS)
    + r")(?![a-z0-9])"
)
_WORDS = re.compile(r"[^\W_]+")


def context_token(lexical: str) -> ContextToken | None:
    """The single lexicon token of a context-cell candidate, or None if it is not one.

    A context cell has at most 4 word tokens, exactly one token from the closed
    currency, UoM, lead-time-unit, or basis lexicon, and no digits outside it.
    """
    text = norm(lexical)
    spans: list[tuple[int, int, ContextToken]] = [
        (start, end, ContextToken("currency", currency=code))
        for start, end, code in currency_tokens(text)
    ]
    for m in _CONTEXT_WORD.finditer(text):
        if any(m.start() < end and start < m.end() for start, end, _ in spans):
            continue
        word = m.group(1)
        if word in LEAD_UNITS:
            token = ContextToken("lead_unit", lead_unit=LEAD_UNITS[word])
        elif word in UOM_SYNONYMS:
            token = ContextToken("uom", uom=UOM_SYNONYMS[word])
        else:
            token = ContextToken("basis", basis=_basis_word(word))
        spans.append((m.start(), m.end(), token))
    if len(spans) != 1:
        return None
    start, end, token = spans[0]
    rest = text[:start] + " " + text[end:]
    if any(char.isdigit() for char in rest) or len(_WORDS.findall(rest)) + 1 > 4:
        return None
    return token


# --- Addendum clauses -----------------------------------------------------------------------------

_MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december"
_MASKS = (
    re.compile(r"\d{4}-\d{2}-\d{2}"),
    re.compile(r"\d{1,2}[./]\d{1,2}[./]\d{2,4}"),
    re.compile(rf"\d{{1,2}} (?:{_MONTHS}) \d{{4}}"),
    re.compile(rf"(?:{_MONTHS}) \d{{1,2}},? \d{{4}}"),
    re.compile(
        r"(?<![a-z0-9])(?:pos|position|item|line|no|nr|ref|article|art|cn item)\.?:?\s*"
        r"[a-z0-9][a-z0-9/.\-]*[a-z0-9]?"
    ),
    re.compile(r"(?<![\w.,])[a-z0-9]+(?:[-/][a-z0-9]+)+(?![\w])"),
    re.compile(r"(?<![\w.,])(?=[a-z0-9]*[a-z])(?=[a-z0-9]*\d)[a-z0-9]+(?![\w])"),
)
_PERCENT = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s?(?:%|percent\b)")
_CLAUSE_NUMBER = re.compile(r"(?<![\w.,])-?\d[\d.,]*(?<![.,])(?![\w%])(?!\s?%)(?!\s?percent\b)")
_LEAD_PHRASE = re.compile(
    r"(?<![\w.,])(\d+)\s*(d|day|days|wk|wks|week|weeks)(?![\w])|ex stock|from stock"
)


def mask_clause(text: str) -> str:
    """Normalized clause text with dates, references, and SKU-like tokens blanked."""
    masked = norm(text)
    for pattern in _MASKS:
        masked = pattern.sub(lambda m: " " * len(m.group(0)), masked)
    return masked


def clause_separator(text: str) -> DecimalSeparator:
    words = re.findall(r"[\d.,]*\d", mask_clause(text))
    return detect_separator(words)


def clause_numbers(text: str, separator: DecimalSeparator | None = None) -> list[Decimal]:
    """Number literals of a clause, excluding dates, references, SKUs, and percentages."""
    masked = mask_clause(text)
    sep = separator or clause_separator(text)
    values = []
    for m in _CLAUSE_NUMBER.finditer(masked):
        value = parse_locale_number(m.group(0), sep)
        if value is not None:
            values.append(value)
    return values


def clause_percents(text: str) -> list[Decimal]:
    masked = mask_clause(text)
    return [Decimal(m.group(1).replace(",", ".")) for m in _PERCENT.finditer(masked)]


def clause_lead_days(text: str) -> list[int]:
    values = []
    for m in _LEAD_PHRASE.finditer(mask_clause(text)):
        if m.group(1) is None:
            values.append(0)
        else:
            weeks = m.group(2) in {"wk", "wks", "week", "weeks"}
            values.append(int(m.group(1)) * (7 if weeks else 1))
    return values


def token_aligned(needle: str, haystack: str) -> bool:
    """Whether normalized ``needle`` occurs in normalized ``haystack`` on token boundaries."""
    n, h = norm(needle), norm(haystack)
    if not n:
        return False
    return re.search(rf"(?<![^\W_]){re.escape(n)}(?![^\W_])", h) is not None


SUPERSEDING_CUES = ("replaces", "supersedes", "in lieu of", "instead of")


def has_superseding_cue(text: str) -> bool:
    lowered = norm(text)
    return any(
        re.search(rf"(?<![a-z]){re.escape(cue)}(?![a-z])", lowered) for cue in SUPERSEDING_CUES
    )


def token_set(text: str) -> frozenset[str]:
    return frozenset(_WORDS.findall(norm(text)))


def jaccard(a: str, b: str) -> Decimal:
    left, right = token_set(a), token_set(b)
    if not left and not right:
        return Decimal(0)
    return Decimal(len(left & right)) / Decimal(len(left | right))
