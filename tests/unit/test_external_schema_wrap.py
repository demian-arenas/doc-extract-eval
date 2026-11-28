"""Offline tests for ExtractBench schema wrap/unwrap and `verify_leaf` integration."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from doc_extract_eval.domain.canonical import sha256_hex
from doc_extract_eval.ingestion.pdf import build_pdf_text_doc
from evals.external.schema_wrap import (
    build_response_model,
    unwrap_payload,
    validate_wrapped_payload,
    wrap_schema,
)

DOC = build_pdf_text_doc(
    "sample_filing.pdf",
    [
        "Filing Manager: Northwind Capital LLC.\nQuarter End: 2025-12-31.\nTotal Value: $2,450.50.",
        "Holdings:\nWidget Corp — 100 shares at $12.50 (restricted: yes).\n"
        "Acme Valve Co — 50 shares at $24.01.\nNotes: verified audited.",
    ],
    sha256_hex(b"sample-pdf"),
)

NATIVE_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "SampleFiling",
    "type": "object",
    "$defs": {
        "Holding": {
            "type": "object",
            "properties": {
                "issuer": {"type": "string"},
                "shares": {"type": "integer"},
                # Deliberately named `value` to prove object keys never collide with leaf wrappers.
                "value": {"type": ["number", "null"]},
                "restricted": {"type": "boolean"},
            },
            "required": ["issuer", "shares", "value", "restricted"],
        },
        "Meta": {
            "type": "object",
            "properties": {"notes": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
            "required": ["notes"],
        },
    },
    "properties": {
        "manager": {"type": "string", "description": "Filing manager name"},
        "total_value": {"type": "number"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "holdings": {"type": "array", "items": {"$ref": "#/$defs/Holding"}},
        "meta": {"anyOf": [{"$ref": "#/$defs/Meta"}, {"type": "null"}]},
    },
    "required": ["manager", "total_value", "tags", "holdings", "meta"],
}


def test_wrap_schema_wraps_every_leaf_and_preserves_objects_arrays_and_defs() -> None:
    wrapped: dict[str, Any] = wrap_schema(NATIVE_SCHEMA, strict=True)
    assert wrapped["type"] == "object"
    assert wrapped["additionalProperties"] is False
    assert set(wrapped["required"]) == {"manager", "total_value", "tags", "holdings", "meta"}

    props: dict[str, Any] = wrapped["properties"]
    assert isinstance(props, dict)
    # Scalar leaf wrapped as {value, evidence}
    manager: dict[str, Any] = props["manager"]
    assert manager["type"] == "object"
    assert set(manager["properties"]) == {"value", "evidence"}
    assert manager["properties"]["value"]["type"] == ["string", "null"]
    assert manager["additionalProperties"] is False

    # Array of primitives wraps items
    assert props["tags"]["type"] == "array"
    assert set(props["tags"]["items"]["properties"]) == {"value", "evidence"}

    # Array of $ref objects keeps $ref, and $defs/Holding wraps its leaves including key "value"
    assert props["holdings"]["items"] == {"$ref": "#/$defs/Holding"}
    holding = wrapped["$defs"]["Holding"]
    assert holding["type"] == "object"
    assert set(holding["properties"]["value"]["properties"]) == {"value", "evidence"}
    assert holding["properties"]["value"]["properties"]["value"]["type"] == ["number", "null"]

    # Nullable $ref object stays a nullable union of $ref and null (not a wrapped leaf).
    assert props["meta"] == {"anyOf": [{"$ref": "#/$defs/Meta"}, {"type": "null"}]}


def test_unwrap_is_lossless_for_accepted_leaves_and_downgrades_unverified_to_null() -> None:
    wrapped_prediction = {
        "manager": {
            "value": "Northwind Capital LLC",
            "evidence": ["Filing Manager: Northwind Capital LLC."],
        },
        "total_value": {"value": 2450.5, "evidence": ["Total Value: $2,450.50."]},
        "tags": [
            {"value": "audited", "evidence": ["Notes: verified audited."]},
            {"value": "hallucinated-tag", "evidence": ["Notes: verified audited."]},
        ],
        "holdings": [
            {
                "issuer": {"value": "Widget Corp", "evidence": ["Widget Corp — 100 shares"]},
                "shares": {"value": 100, "evidence": ["Widget Corp — 100 shares"]},
                "value": {"value": 12.5, "evidence": ["100 shares at $12.50"]},
                "restricted": {"value": True, "evidence": []},
            },
            {
                "issuer": {"value": "Acme Valve Co", "evidence": ["Acme Valve Co — 50 shares"]},
                "shares": {"value": 999, "evidence": ["Acme Valve Co — 50 shares"]},  # wrong number
                "value": {"value": 24.01, "evidence": []},  # missing quote
                "restricted": {"value": False, "evidence": []},
            },
        ],
        "meta": {"notes": {"value": None, "evidence": []}},
    }

    assert validate_wrapped_payload(wrapped_prediction, NATIVE_SCHEMA) == []

    # Unverified unwrap is lossless for every leaf.
    raw = unwrap_payload(wrapped_prediction, NATIVE_SCHEMA, DOC, verify=False)
    assert raw.value == {
        "manager": "Northwind Capital LLC",
        "total_value": 2450.5,
        "tags": ["audited", "hallucinated-tag"],
        "holdings": [
            {"issuer": "Widget Corp", "shares": 100, "value": 12.5, "restricted": True},
            {"issuer": "Acme Valve Co", "shares": 999, "value": 24.01, "restricted": False},
        ],
        "meta": {"notes": None},
    }
    assert raw.stats.downgraded_leaves == 0

    # Verified unwrap keeps every valid leaf losslessly and turns failed leaves to None.
    verified = unwrap_payload(wrapped_prediction, NATIVE_SCHEMA, DOC, verify=True)
    assert verified.value == {
        "manager": "Northwind Capital LLC",
        "total_value": 2450.5,
        "tags": ["audited", None],
        "holdings": [
            {"issuer": "Widget Corp", "shares": 100, "value": 12.5, "restricted": True},
            {"issuer": "Acme Valve Co", "shares": None, "value": None, "restricted": False},
        ],
        "meta": {"notes": None},
    }
    assert verified.stats.verified_leaves == 7
    assert verified.stats.downgraded_leaves == 3
    assert verified.stats.skipped_bool_or_null == 3  # 2 bools + 1 null


def test_response_model_validates_wrapped_json_and_rejects_unwrapped_leaves() -> None:
    model = build_response_model(NATIVE_SCHEMA)
    valid = {
        "manager": {"value": "Northwind Capital LLC", "evidence": ["Northwind Capital LLC"]},
        "total_value": {"value": 2450.5, "evidence": ["$2,450.50"]},
        "tags": [],
        "holdings": [],
        "meta": None,
    }
    parsed = model.model_validate_json(json.dumps(valid))
    assert parsed.model_dump()["manager"]["value"] == "Northwind Capital LLC"

    bad = dict(valid, manager="Northwind Capital LLC")  # missing {value, evidence} wrapper
    with pytest.raises(ValidationError, match="leaf must be"):
        model.model_validate_json(json.dumps(bad))
