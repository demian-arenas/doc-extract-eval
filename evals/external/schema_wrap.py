"""Schema-guided leaf wrapping and unwrapping for ExtractBench (SPEC §5.7, §6.7).

Every primitive leaf in a document's native ``data_schema`` is wrapped as::

    {"value": <nullable leaf>, "evidence": [<verbatim quote>, ...]}

Objects (even those with a native property named ``"value"``) and arrays keep
their structure while their nested leaves are wrapped. Unwrapping walks the
prediction in lockstep with the native schema: accepted leaves (and all
unverified runs) unwrap losslessly to the native schema shape; under
verification, every non-null, non-boolean leaf is checked with
:func:`doc_extract_eval.extraction.verify.verify_leaf`, and any leaf that fails
becomes ``null`` (``None``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, JsonValue

from doc_extract_eval.domain.models import TextDocIR
from doc_extract_eval.extraction.verify import verify_leaf

_PRIMITIVE_TYPES = frozenset({"string", "number", "integer", "boolean", "null"})
_STRICT_DROPPED_KEYS = frozenset({"$schema", "title", "default", "format"})


@dataclass
class LeafStats:
    """Per-document leaf verification accounting."""

    total_leaves: int = 0
    non_null_leaves: int = 0
    verified_leaves: int = 0
    downgraded_leaves: int = 0
    skipped_bool_or_null: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "total_leaves": self.total_leaves,
            "non_null_leaves": self.non_null_leaves,
            "verified_leaves": self.verified_leaves,
            "downgraded_leaves": self.downgraded_leaves,
            "skipped_bool_or_null": self.skipped_bool_or_null,
        }


@dataclass(frozen=True)
class UnwrapResult:
    """Native-schema prediction after unwrapping (and optional verification)."""

    value: JsonValue
    stats: LeafStats


def _defs_of(root: Mapping[str, Any]) -> Mapping[str, Any]:
    defs = root.get("$defs")
    if isinstance(defs, Mapping):
        return defs
    legacy = root.get("definitions")
    return legacy if isinstance(legacy, Mapping) else {}


def _resolve_ref(node: Mapping[str, Any], defs: Mapping[str, Any]) -> Mapping[str, Any]:
    seen: set[str] = set()
    current: Mapping[str, Any] = node
    while "$ref" in current and isinstance(current["$ref"], str):
        ref = current["$ref"]
        if ref in seen:
            break
        seen.add(ref)
        if ref.startswith("#/$defs/"):
            target = defs.get(ref.removeprefix("#/$defs/"))
        elif ref.startswith("#/definitions/"):
            target = defs.get(ref.removeprefix("#/definitions/"))
        else:
            break
        if not isinstance(target, Mapping):
            break
        current = target
    return current


def _is_null_schema(node: Mapping[str, Any]) -> bool:
    return node.get("type") == "null" and len(node) == 1


def _is_object_schema(node: Mapping[str, Any]) -> bool:
    node_type = node.get("type")
    if "properties" in node or node_type == "object":
        return True
    return isinstance(node_type, list) and "object" in node_type


def _is_array_schema(node: Mapping[str, Any]) -> bool:
    node_type = node.get("type")
    if node_type == "array" or "items" in node:
        return True
    return isinstance(node_type, list) and "array" in node_type


def _is_container(node: Mapping[str, Any], defs: Mapping[str, Any]) -> bool:
    resolved = _resolve_ref(node, defs)
    if _is_object_schema(resolved) or _is_array_schema(resolved):
        return True
    for kw in ("anyOf", "oneOf"):
        branches = resolved.get(kw)
        if isinstance(branches, list) and any(
            isinstance(b, Mapping) and not _is_null_schema(b) and _is_container(b, defs)
            for b in branches
        ):
            return True
    return False


def _clean_leaf_value_schema(node: Mapping[str, Any], *, strict: bool) -> dict[str, JsonValue]:
    """Build a nullable JSON Schema for the ``value`` member of a wrapped leaf."""
    if "anyOf" in node and isinstance(node["anyOf"], list):
        branches: list[JsonValue] = []
        has_null = False
        for branch in node["anyOf"]:
            if not isinstance(branch, Mapping):
                continue
            if _is_null_schema(branch):
                has_null = True
                branches.append({"type": "null"})
            else:
                cleaned = _strip_leaf(branch, strict=strict)
                branches.append(cleaned)
        if not has_null:
            branches.append({"type": "null"})
        return {"anyOf": branches}

    cleaned = _strip_leaf(node, strict=strict)
    node_type = cleaned.get("type")
    if isinstance(node_type, str):
        if node_type != "null":
            cleaned["type"] = [node_type, "null"]
    elif isinstance(node_type, list):
        if "null" not in node_type:
            cleaned["type"] = [*node_type, "null"]
    elif "enum" in cleaned and isinstance(cleaned["enum"], list):
        if None not in cleaned["enum"]:
            cleaned["enum"] = [*cleaned["enum"], None]
    else:
        return {"anyOf": [cleaned, {"type": "null"}]}
    return cleaned


def _strip_leaf(node: Mapping[str, Any], *, strict: bool) -> dict[str, JsonValue]:
    dropped = _STRICT_DROPPED_KEYS if strict else frozenset()
    if strict and "enum" in node:
        dropped = dropped | {"description"}
    out: dict[str, JsonValue] = {}
    for key, val in node.items():
        if key in dropped:
            continue
        out[key] = cast(JsonValue, val)
    return out


def _leaf_wrapper(
    value_schema: dict[str, JsonValue], description: str | None
) -> dict[str, JsonValue]:
    wrapper: dict[str, JsonValue] = {
        "type": "object",
        "properties": {
            "value": value_schema,
            "evidence": {
                "type": "array",
                "items": {"type": "string"},
            },
        },
        "required": ["value", "evidence"],
        "additionalProperties": False,
    }
    if description:
        wrapper["description"] = description
    return wrapper


def _wrap_node(
    node: Mapping[str, Any],
    defs: Mapping[str, Any],
    *,
    strict: bool,
) -> dict[str, JsonValue]:
    # Direct $ref: target in $defs is transformed in place, so preserve $ref cleanly.
    if "$ref" in node and isinstance(node["$ref"], str):
        out: dict[str, JsonValue] = {"$ref": node["$ref"]}
        if not strict and isinstance(node.get("description"), str):
            out["description"] = node["description"]
        return out

    # Union (anyOf / oneOf): wrap as one leaf if all non-null branches are leaves;
    # otherwise preserve the container union and transform each container branch.
    for kw in ("anyOf", "oneOf"):
        branches = node.get(kw)
        if isinstance(branches, list):
            if not _is_container(node, defs):
                desc = node.get("description") if isinstance(node.get("description"), str) else None
                return _leaf_wrapper(_clean_leaf_value_schema(node, strict=strict), desc)
            transformed: list[JsonValue] = []
            for branch in branches:
                if not isinstance(branch, Mapping):
                    continue
                if _is_null_schema(branch):
                    transformed.append({"type": "null"})
                else:
                    transformed.append(_wrap_node(branch, defs, strict=strict))
            result: dict[str, JsonValue] = {"anyOf": transformed}
            if isinstance(node.get("description"), str):
                result["description"] = node["description"]
            return result

    # Object schema (may be nullable via type: ["object", "null"]).
    if _is_object_schema(node):
        raw_props = node.get("properties")
        props: dict[str, JsonValue] = {}
        if isinstance(raw_props, Mapping):
            for key, sub in raw_props.items():
                if isinstance(sub, Mapping):
                    props[str(key)] = _wrap_node(sub, defs, strict=strict)
        obj: dict[str, JsonValue] = {
            "type": "object",
            "properties": props,
            "required": list(props) if strict else cast(JsonValue, list(node.get("required", ()))),
            "additionalProperties": False
            if strict
            else cast(JsonValue, node.get("additionalProperties", False)),
        }
        if isinstance(node.get("description"), str):
            obj["description"] = node["description"]
        node_type = node.get("type")
        if isinstance(node_type, list) and "null" in node_type:
            return {"anyOf": [obj, {"type": "null"}]}
        return obj

    # Array schema (may be nullable via type: ["array", "null"]).
    if _is_array_schema(node):
        raw_items = node.get("items")
        items: JsonValue = (
            _wrap_node(raw_items, defs, strict=strict)
            if isinstance(raw_items, Mapping)
            else _leaf_wrapper(
                {"anyOf": [{"type": "string"}, {"type": "number"}, {"type": "null"}]}, None
            )
        )
        arr: dict[str, JsonValue] = {"type": "array", "items": items}
        if isinstance(node.get("description"), str):
            arr["description"] = node["description"]
        node_type = node.get("type")
        if isinstance(node_type, list) and "null" in node_type:
            return {"anyOf": [arr, {"type": "null"}]}
        return arr

    # Primitive / enum leaf.
    desc = node.get("description") if isinstance(node.get("description"), str) else None
    return _leaf_wrapper(_clean_leaf_value_schema(node, strict=strict), desc)


def wrap_schema(
    native_schema: Mapping[str, Any],
    *,
    strict: bool = True,
) -> dict[str, JsonValue]:
    """Transform a native ExtractBench JSON Schema so every leaf becomes ``{value, evidence}``."""
    defs = _defs_of(native_schema)
    wrapped = _wrap_node(native_schema, defs, strict=strict)
    if defs:
        wrapped_defs: dict[str, JsonValue] = {}
        for name, sub in defs.items():
            if isinstance(sub, Mapping):
                wrapped_defs[str(name)] = _wrap_node(sub, defs, strict=strict)
        defs_key = "$defs" if "$defs" in native_schema else "definitions"
        wrapped[defs_key] = wrapped_defs
    return wrapped


# --- Schema-guided validation & unwrapping ------------------------------------------------------


def _pick_non_null_branch(
    node: Mapping[str, Any], defs: Mapping[str, Any]
) -> Mapping[str, Any] | None:
    for kw in ("anyOf", "oneOf"):
        branches = node.get(kw)
        if isinstance(branches, list):
            for branch in branches:
                if isinstance(branch, Mapping) and not _is_null_schema(branch):
                    return _resolve_ref(branch, defs)
    return None


def _leaf_type_matches(value: Any, node: Mapping[str, Any]) -> bool:
    if value is None:
        return True
    if "anyOf" in node and isinstance(node["anyOf"], list):
        return any(isinstance(b, Mapping) and _leaf_type_matches(value, b) for b in node["anyOf"])
    if "enum" in node and isinstance(node["enum"], list):
        return value in node["enum"]
    node_type = node.get("type")
    allowed = (
        node_type
        if isinstance(node_type, list)
        else ([node_type] if isinstance(node_type, str) else [])
    )
    if not allowed:
        return isinstance(value, str | int | float | bool)
    for t in allowed:
        if t == "string" and isinstance(value, str):
            return True
        if t == "boolean" and isinstance(value, bool):
            return True
        if t == "integer" and isinstance(value, int) and not isinstance(value, bool):
            return True
        if t == "number" and isinstance(value, int | float) and not isinstance(value, bool):
            return True
        if t == "null" and value is None:
            return True
    return False


def validate_wrapped_payload(
    payload: Any,
    native_schema: Mapping[str, Any],
) -> list[str]:
    """Validate that ``payload`` conforms to ``wrap_schema(native_schema)``; empty list = valid."""
    defs = _defs_of(native_schema)
    errors: list[str] = []

    def check(value: Any, schema_node: Mapping[str, Any], path: str) -> None:
        resolved = _resolve_ref(schema_node, defs)
        if _is_container(resolved, defs):
            branch = _pick_non_null_branch(resolved, defs)
            effective = branch if branch is not None else resolved
            if value is None:
                return
            if _is_object_schema(effective):
                if not isinstance(value, Mapping):
                    errors.append(f"{path}: expected object, got {type(value).__name__}")
                    return
                props = effective.get("properties")
                if isinstance(props, Mapping):
                    for key, sub in props.items():
                        if key in value and isinstance(sub, Mapping):
                            check(value[key], sub, f"{path}.{key}")
                return
            if _is_array_schema(effective):
                if not isinstance(value, list):
                    errors.append(f"{path}: expected array, got {type(value).__name__}")
                    return
                items = effective.get("items")
                if isinstance(items, Mapping):
                    for idx, elem in enumerate(value):
                        check(elem, items, f"{path}[{idx}]")
                return
        # Leaf node: must be {"value": ..., "evidence": [str, ...]}
        if not isinstance(value, Mapping):
            errors.append(
                f"{path}: leaf must be {{value, evidence}} object, got {type(value).__name__}"
            )
            return
        if "value" not in value or "evidence" not in value:
            errors.append(f"{path}: leaf object must have 'value' and 'evidence' keys")
            return
        extra = sorted(set(value) - {"value", "evidence"})
        if extra:
            errors.append(f"{path}: unexpected leaf keys {extra}")
        ev = value["evidence"]
        if not isinstance(ev, list) or not all(isinstance(q, str) for q in ev):
            errors.append(f"{path}.evidence: must be a list of strings")
        if not _leaf_type_matches(value["value"], resolved):
            errors.append(f"{path}.value: value type does not match leaf schema")

    check(payload, native_schema, "$")
    return errors


def unwrap_payload(
    wrapped: Any,
    native_schema: Mapping[str, Any],
    doc: TextDocIR | None = None,
    *,
    verify: bool = False,
) -> UnwrapResult:
    """Unwrap a wrapped prediction back to the native schema, optionally running ``verify_leaf``.

    When ``verify=False``, every leaf unwraps losslessly to its ``value``.
    When ``verify=True``, every non-null, non-boolean leaf must pass
    :func:`verify_leaf` against ``doc``; failed leaves become ``None`` (``null``).
    """
    if verify and doc is None:
        raise ValueError("doc is required when verify=True")
    defs = _defs_of(native_schema)
    stats = LeafStats()

    def walk(value: Any, schema_node: Mapping[str, Any]) -> JsonValue:
        resolved = _resolve_ref(schema_node, defs)
        if _is_container(resolved, defs):
            branch = _pick_non_null_branch(resolved, defs)
            effective = branch if branch is not None else resolved
            if value is None:
                return None
            if _is_object_schema(effective):
                if not isinstance(value, Mapping):
                    return None
                props = effective.get("properties")
                out: dict[str, JsonValue] = {}
                if isinstance(props, Mapping):
                    for key, sub in props.items():
                        if key in value and isinstance(sub, Mapping):
                            out[str(key)] = walk(value[key], sub)
                return out
            if _is_array_schema(effective):
                if not isinstance(value, list):
                    return None
                items = effective.get("items")
                if isinstance(items, Mapping):
                    return [walk(elem, items) for elem in value]
                return cast(JsonValue, value)

        # Leaf node.
        stats.total_leaves += 1
        if isinstance(value, Mapping) and "value" in value:
            leaf_val = value["value"]
            raw_ev = value.get("evidence")
            quotes: Sequence[str] = (
                [q for q in raw_ev if isinstance(q, str)] if isinstance(raw_ev, list) else ()
            )
        else:
            leaf_val = value
            quotes = ()

        if leaf_val is None or isinstance(leaf_val, bool):
            stats.skipped_bool_or_null += 1
            return cast(JsonValue, leaf_val)

        stats.non_null_leaves += 1
        if not verify:
            return cast(JsonValue, leaf_val)
        assert doc is not None
        if verify_leaf(leaf_val, quotes, doc):
            stats.verified_leaves += 1
            return cast(JsonValue, leaf_val)
        stats.downgraded_leaves += 1
        return None

    return UnwrapResult(value=walk(wrapped, native_schema), stats=stats)


def build_response_model(native_schema: Mapping[str, Any]) -> type[BaseModel]:
    """Build a Pydantic v2 model that validates JSON replies against ``wrap_schema(native_schema)``.

    Validation failures raise ``pydantic.ValidationError`` so
    `OpenAICompatibleClient` triggers its bounded single-repair flow identically
    to the primary synthetic schemas.
    """
    from pydantic import model_validator

    class WrappedExternalResponse(BaseModel):
        model_config = ConfigDict(frozen=True, extra="allow")

        @model_validator(mode="after")
        def _validate_against_wrapped_schema(self) -> WrappedExternalResponse:
            errors = validate_wrapped_payload(self.model_dump(), native_schema)
            if errors:
                raise ValueError("; ".join(errors[:20]))
            return self

    return WrappedExternalResponse
