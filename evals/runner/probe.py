"""`python -m evals probe`: capability-probe one candidate model (SPEC §6.6, ADR-003).

The probe sends what every client sends first, the capability probe, then one
tiny structured-output call, through the same `OpenAICompatibleClient` the
runner uses, under a hard spend cap. It reports the detected capabilities, the
model ID the provider returned, and each reply's usage block reduced to its
numeric keys (the usage dialect), so the operator can check how the provider
reports cached and reasoning tokens before a model is priced and selected.

It is live by design. ``replay`` re-reads a recorded probe cassette offline,
and ``record_to`` saves the live exchange as a cassette, the usage-dialect
fixture that replay tests then read. Nothing printed ever includes a header
or a credential.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict, JsonValue

from doc_extract_eval.llm.budget import BudgetGuard
from doc_extract_eval.llm.cassette import Cassette, RecordingTransport, ReplayTransport
from doc_extract_eval.llm.client import LlmRequest
from doc_extract_eval.llm.openai_compatible import OpenAICompatibleClient
from doc_extract_eval.llm.strict import strict_json_schema

from .pricing import PricingEntry

CALL_TASK = 'Reply with the JSON object {"ok": true}.'
CALL_MAX_OUTPUT_TOKENS = 2000
CALL_REPEAT = 1  # the probe itself always uses repeat 0, so the call's record stays distinct


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ok: bool


def structured_call(budgets: tuple[BudgetGuard, ...]) -> LlmRequest:
    """The tiny structured-output call: a strict one-field JSON Schema reply."""
    return LlmRequest(
        call_type="package",
        messages=({"role": "user", "content": CALL_TASK},),
        response_model=Answer,
        schema_name="answer",
        json_schema=strict_json_schema(Answer),
        max_output_tokens=CALL_MAX_OUTPUT_TOKENS,
        repeat_index=CALL_REPEAT,
        budgets=budgets,
    )


def usage_dialect(block: JsonValue) -> JsonValue:
    """A usage block with only its numeric, boolean, and null leaves: text is dropped."""
    if isinstance(block, dict):
        return {
            key: usage_dialect(value)
            for key, value in sorted(block.items())
            if isinstance(value, dict | bool | int | float) or value is None
        }
    return block if isinstance(block, bool | int | float) or block is None else None


@dataclass(frozen=True)
class ProbeReport:
    model: str
    request_model: str
    outcome: str
    capabilities: dict[str, JsonValue] | None
    models_returned: tuple[str, ...]
    usage: tuple[JsonValue, ...]  # one sanitized usage block per recorded reply, in order
    cost_usd: Decimal

    def as_json(self) -> dict[str, JsonValue]:
        return {
            "model": self.model,
            "request_model": self.request_model,
            "outcome": self.outcome,
            "capabilities": self.capabilities,
            "models_returned": list(self.models_returned),
            "usage_dialect": list(self.usage),
            "cost_usd": f"{self.cost_usd:f}",
        }


def run_probe(
    entry: PricingEntry,
    *,
    max_usd: Decimal,
    live: tuple[httpx.BaseTransport, str, str | None] | None = None,
    replay: Path | None = None,
    record_to: Path | None = None,
) -> ProbeReport:
    """Probe the model of ``entry`` live (transport, base URL, key) or replay a probe cassette."""
    if (live is None) == (replay is None):
        raise ValueError("probe needs exactly one of a live endpoint or a --replay cassette")
    cassette = Cassette.load(replay) if replay is not None else Cassette()
    base_url = api_key = None
    transport: httpx.BaseTransport
    if live is not None:
        upstream, base_url, api_key = live
        transport = RecordingTransport(upstream, cassette, entry.pricing, persist_to=record_to)
    else:
        transport = ReplayTransport(cassette)
    client = OpenAICompatibleClient(
        transport=transport,
        model=entry.pricing.model,
        pricing=entry.pricing,
        base_url=base_url,
        api_key=api_key,
        reasoning_effort=entry.reasoning_effort,
        reasoning_format=entry.reasoning_format,
        provider_model=entry.provider_model,
    )
    try:
        response = client.complete(structured_call((BudgetGuard(max_usd),)))
    finally:
        client.close()
    capabilities = client.capabilities
    records = list(cassette)
    return ProbeReport(
        model=entry.pricing.model,
        request_model=entry.request_model,
        outcome=response.outcome,
        capabilities=None if capabilities is None else capabilities.model_dump(mode="json"),
        models_returned=tuple(
            sorted({c.model_returned for c in response.calls if c.model_returned})
        ),
        usage=tuple(usage_dialect(_body(r.response).get("usage")) for r in records),
        cost_usd=sum((c.cost_usd for c in response.calls), Decimal(0)),
    )


def _body(response: dict[str, JsonValue]) -> dict[str, JsonValue]:
    body = response.get("body")
    return body if isinstance(body, dict) else {}
