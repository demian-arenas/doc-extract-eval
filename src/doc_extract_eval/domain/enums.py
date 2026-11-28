"""Closed enums of the product vocabulary (SPEC §2, §5.7)."""

from __future__ import annotations

from enum import StrEnum


class BaseUom(StrEnum):
    """Base units. Packs (BX, CS, RL, ...) are always converted to these and never emitted."""

    EA = "EA"
    PAIR = "PAIR"
    SET = "SET"
    M = "M"
    MM = "MM"
    FT = "FT"
    IN = "IN"
    M2 = "M2"
    KG = "KG"
    G = "G"
    LB = "LB"
    L = "L"
    ML = "ML"
    HR = "HR"


class CurrencyCode(StrEnum):
    USD = "USD"
    EUR = "EUR"
    GBP = "GBP"
    CHF = "CHF"
    CAD = "CAD"


class AbstainReason(StrEnum):
    EXPLICIT_UNANSWERABLE = "EXPLICIT_UNANSWERABLE"
    NOT_IN_SOURCE = "NOT_IN_SOURCE"
    AMBIGUOUS_SOURCE = "AMBIGUOUS_SOURCE"
    UNKNOWN_UOM = "UNKNOWN_UOM"
    PARSE_FAILED = "PARSE_FAILED"
    ARITHMETIC_MISMATCH = "ARITHMETIC_MISMATCH"
    FORMULA_UNCACHED = "FORMULA_UNCACHED"
    NO_TABLE_DETECTED = "NO_TABLE_DETECTED"
    UNPARSED_AMENDMENT = "UNPARSED_AMENDMENT"
    AMENDMENT_CONFLICT = "AMENDMENT_CONFLICT"
    CITATION_MISMATCH = "CITATION_MISMATCH"
    MODEL_ABSTAINED = "MODEL_ABSTAINED"
    OUTPUT_TRUNCATED = "OUTPUT_TRUNCATED"
    SCHEMA_INVALID = "SCHEMA_INVALID"
    PROVIDER_ERROR = "PROVIDER_ERROR"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"


class AmendmentOp(StrEnum):
    SET_QUANTITY = "SET_QUANTITY"
    SET_UNIT_PRICE = "SET_UNIT_PRICE"
    SET_EXTENDED_PRICE = "SET_EXTENDED_PRICE"
    APPLY_DISCOUNT = "APPLY_DISCOUNT"
    DELETE_LINE = "DELETE_LINE"
    SUBSTITUTE_ITEM = "SUBSTITUTE_ITEM"
    SET_LEAD_TIME = "SET_LEAD_TIME"


class DerivationKind(StrEnum):
    """The seven closed derivations that link cited evidence to a claimed value (SPEC §5.7)."""

    IDENTITY = "identity"
    PACK_CONVERSION = "pack_conversion"
    PRICE_BASIS = "price_basis"
    EXTENDED_FROM_QTY_UNIT = "extended_from_qty_unit"
    UNIT_FROM_EXTENDED = "unit_from_extended"
    DISCOUNT = "discount"
    AMENDMENT_SET = "amendment_set"
