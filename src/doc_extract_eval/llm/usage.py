"""Usage-dialect mapping: one pure function per provider usage block (SPEC §5.5).

A mapper reads only the response's ``usage`` object and never its extraction
content. A missing count maps to 0, so a provider that does not report cached
tokens is billed at the full input price (an upper bound). OpenAI-compatible
routers (OpenRouter, and the Google and Qwen compatibility endpoints) share the
`openai` dialect: they nest the same detail blocks, may send them as ``null`` or
leave them out, and add keys of their own (such as ``cost``), which are ignored.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Literal

from pydantic import JsonValue

from doc_extract_eval.domain.models import Usage

UsageDialect = Literal["openai", "systemone"]
UsageMapper = Callable[[Mapping[str, JsonValue]], Usage | None]


def _count(block: JsonValue, key: str) -> int:
    if not isinstance(block, dict):
        return 0
    value = block.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def openai_usage(body: Mapping[str, JsonValue]) -> Usage | None:
    """Map an OpenAI-style ``usage`` block; None when the response reports no usage.

    Cached tokens come from ``prompt_tokens_details.cached_tokens`` and reasoning
    tokens from ``completion_tokens_details.reasoning_tokens``. Reasoning tokens are
    part of ``completion_tokens`` in this dialect, so they are not billed twice.
    """
    usage = body.get("usage")
    if not isinstance(usage, dict):
        return None
    prompt = _count(usage, "prompt_tokens")
    completion = _count(usage, "completion_tokens")
    return Usage(
        prompt_tokens=prompt,
        # Cached tokens are a part of the prompt; a larger count would bill below zero.
        cached_prompt_tokens=min(
            _count(usage.get("prompt_tokens_details"), "cached_tokens"), prompt
        ),
        completion_tokens=completion,
        reasoning_tokens=_count(usage.get("completion_tokens_details"), "reasoning_tokens"),
    )


def openai_reports(body: Mapping[str, JsonValue]) -> tuple[bool, bool]:
    """Whether an OpenAI-style usage block reports (cached tokens, reasoning tokens)."""
    usage = body.get("usage")
    if not isinstance(usage, dict):
        return False, False
    prompt = usage.get("prompt_tokens_details")
    completion = usage.get("completion_tokens_details")
    return (
        isinstance(prompt, dict) and "cached_tokens" in prompt,
        isinstance(completion, dict) and "reasoning_tokens" in completion,
    )


def systemone_usage(body: Mapping[str, JsonValue]) -> Usage | None:
    """Map a System One (Jev) ``usage`` block (``input_tokens`` / ``output_tokens``)."""
    usage = body.get("usage")
    if not isinstance(usage, dict):
        return None
    return Usage(
        prompt_tokens=_count(usage, "input_tokens"),
        cached_prompt_tokens=0,
        completion_tokens=_count(usage, "output_tokens"),
        reasoning_tokens=0,
    )


def systemone_reports(body: Mapping[str, JsonValue]) -> tuple[bool, bool]:
    del body
    return False, False


USAGE_MAPPERS: dict[str, UsageMapper] = {
    "openai": openai_usage,
    "systemone": systemone_usage,
}
REPORT_PROBES: dict[str, Callable[[Mapping[str, JsonValue]], tuple[bool, bool]]] = {
    "openai": openai_reports,
    "systemone": systemone_reports,
}
ZERO_USAGE = Usage(prompt_tokens=0, cached_prompt_tokens=0, completion_tokens=0, reasoning_tokens=0)
