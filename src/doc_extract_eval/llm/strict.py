"""Finite strict JSON Schemas generated from Pydantic models (SPEC §5.4)."""

from __future__ import annotations

from typing import cast

from pydantic import BaseModel, JsonValue

_DROPPED = frozenset({"title", "default"})


def _strict(node: JsonValue) -> JsonValue:
    if isinstance(node, list):
        return [_strict(item) for item in node]
    if not isinstance(node, dict):
        return node
    dropped = _DROPPED | ({"description"} if "enum" in node else set())
    out: dict[str, JsonValue] = {k: _strict(v) for k, v in node.items() if k not in dropped}
    properties = node.get("properties")
    if isinstance(properties, dict):
        out["properties"] = {name: _strict(sub) for name, sub in properties.items()}
        out["required"] = list(properties)
        out["additionalProperties"] = False
    return out


def strict_json_schema(model: type[BaseModel]) -> dict[str, JsonValue]:
    """The model's validation schema with every property required and no extra keys.

    Titles, defaults, and enum docstrings are dropped, every object closes
    ``additionalProperties``, and nullable members stay required, as strict
    structured output demands.
    """
    schema = cast(JsonValue, model.model_json_schema(mode="validation"))
    result = _strict(schema)
    assert isinstance(result, dict)
    return result
