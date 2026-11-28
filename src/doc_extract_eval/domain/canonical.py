"""Canonical JSON, exact `Decimal` rendering, quantization, and content hashes (SPEC §2).

Canonical JSON is UTF-8 with sorted keys and separators ``(",", ":")``. Every
`Decimal` is rendered by :func:`decimal_str`, so two equal values always hash
the same. Floats are rejected: money and quantities never pass through binary
floating point.
"""

from __future__ import annotations

import enum
import hashlib
import json
from collections.abc import Mapping
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Context, Decimal, InvalidOperation

from pydantic import BaseModel

UNIT_PRICE_QUANTUM = Decimal("0.0001")
EXTENDED_PRICE_QUANTUM = Decimal("0.01")

# Wide enough that no generated or parsed procurement value is ever rounded by
# the arithmetic context before an explicit quantization.
_EXACT = Context(prec=80, rounding=ROUND_HALF_UP)


def decimal_str(value: Decimal) -> str:
    """Render a finite `Decimal` canonically: normalized, positional, no exponent.

    Normalization is exact (no context rounding), ``-0`` renders as ``"0"``, and
    equal values always render identically (``1.50`` and ``15E-1`` → ``"1.5"``).
    """
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"decimal_str needs a finite Decimal, got {value!r}")
    sign, digits, exponent = value.as_tuple()
    assert isinstance(exponent, int)
    if not any(digits):
        return "0"
    trimmed = list(digits)
    while trimmed[-1] == 0:
        trimmed.pop()
        exponent += 1
    return format(Decimal((sign, tuple(trimmed), exponent)), "f")


def parse_decimal(value: object) -> Decimal:
    """Parse a `Decimal`, int, or numeric string; reject floats, bools, and non-finite values."""
    if isinstance(value, bool | float):
        raise ValueError(f"{type(value).__name__} is not an exact decimal; pass a str or Decimal")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        try:
            result = Decimal(value.strip())
        except InvalidOperation as exc:
            raise ValueError(f"not a decimal number: {value!r}") from exc
    else:
        raise ValueError(f"cannot parse a Decimal from {type(value).__name__}")
    if not result.is_finite():
        raise ValueError(f"decimal must be finite, got {value!r}")
    return result


def quantize(value: Decimal, quantum: Decimal) -> Decimal:
    """Round ``value`` to ``quantum`` with `ROUND_HALF_UP` (ties away from zero)."""
    return value.quantize(quantum, rounding=ROUND_HALF_UP, context=_EXACT)


def quantize_unit_price(value: Decimal) -> Decimal:
    """Quantize a unit price to 0.0001, `ROUND_HALF_UP`."""
    return quantize(value, UNIT_PRICE_QUANTUM)


def quantize_extended_price(value: Decimal) -> Decimal:
    """Quantize an extended price to 0.01, `ROUND_HALF_UP`."""
    return quantize(value, EXTENDED_PRICE_QUANTUM)


def exact_mul(a: Decimal, b: Decimal) -> Decimal:
    """Multiply without rounding at any precision a procurement value can reach."""
    return _EXACT.multiply(a, b)


def exact_div(a: Decimal, b: Decimal) -> Decimal:
    """Divide at 80 significant digits; callers quantize the result once."""
    return _EXACT.divide(a, b)


def to_canonical_data(value: object) -> object:
    """Convert a value into plain JSON data with canonical `Decimal` strings.

    Models are dumped in JSON mode (computed fields included). Tuples become
    lists, enums their values, dates ISO strings. Floats raise `TypeError`.
    """
    if isinstance(value, BaseModel):
        return to_canonical_data(value.model_dump(mode="json"))
    if isinstance(value, Decimal):
        return decimal_str(value)
    if isinstance(value, enum.Enum):
        return to_canonical_data(value.value)
    if isinstance(value, bool | int | str) or value is None:
        return value
    if isinstance(value, float):
        raise TypeError("canonical JSON rejects floats; use Decimal")
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Mapping):
        out: dict[str, object] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"canonical JSON keys must be str, got {type(key).__name__}")
            out[key] = to_canonical_data(item)
        return out
    if isinstance(value, list | tuple):
        return [to_canonical_data(item) for item in value]
    raise TypeError(f"canonical JSON cannot encode {type(value).__name__}")


def canonical_json(value: object) -> bytes:
    """Return the canonical JSON bytes of ``value`` (sorted keys, compact, UTF-8)."""
    return json.dumps(
        to_canonical_data(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_sha256(value: object) -> str:
    """Lowercase hex SHA-256 of the canonical JSON of ``value``."""
    return sha256_hex(canonical_json(value))


def pricing_sha(
    model_requested: str,
    input_per_1m: Decimal,
    cached_input_per_1m: Decimal,
    output_per_1m: Decimal,
) -> str:
    """SHA-256 of the canonical dict of one model's prices (SPEC §2).

    The service feeds it environment prices and the evaluation feeds it the
    model's ``evals/pricing.toml`` entry, so both hash prices the same way.
    """
    return canonical_sha256(
        {
            "model_requested": model_requested,
            "input_per_1m": parse_decimal(input_per_1m),
            "cached_input_per_1m": parse_decimal(cached_input_per_1m),
            "output_per_1m": parse_decimal(output_per_1m),
        }
    )
