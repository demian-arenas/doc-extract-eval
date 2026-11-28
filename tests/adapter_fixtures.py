"""Real-provider adapter fixtures for M1: one scenario per adapter behavior (SPEC §5.5, AC #13).

Each scenario drives the adapter, or `execute_arm`, through its public seam. The
live recorder (`tests/live/test_record_adapter_fixtures.py`) runs a scenario
against the provider under a spend cap and saves what it sent and received; the
replay tests (`tests/unit/test_adapter_fixtures.py`) run the same scenario against
that committed cassette, offline. Nothing here writes a model answer: every
response in a fixture is the provider's own.
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Callable
from functools import cache
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict

from doc_extract_eval.domain.models import DocumentIR
from doc_extract_eval.extraction.pipeline import ArmOutcome, execute_arm
from doc_extract_eval.extraction.schemas import LlmDecimal
from doc_extract_eval.llm.budget import BudgetGuard
from doc_extract_eval.llm.client import DEFAULT_MAX_OUTPUT_TOKENS, LlmRequest, LlmResponse
from doc_extract_eval.llm.openai_compatible import OpenAICompatibleClient
from doc_extract_eval.llm.strict import strict_json_schema
from evals.runner.pricing import PRICING, PricingEntry, load_pricing
from evals.runner.run import RunSpec

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures" / "llm"
# The IRs the package-level fixtures were recorded from (generator 1.0.0), pinned so that a
# generator change never changes their requests and forces a paid re-recording.
RECORDED_IRS = FIXTURES / "recorded_irs.json.gz"
M1 = "gpt-6-luna"
PACKAGE = "dev-A-01"  # a pilot package (dev dialect A)
PROBE_REPEAT = 1  # the scenario's call uses repeat 1, so the probe's repeat 0 is visible
LENGTH_MAX_OUTPUT_TOKENS = 2000  # far below what the whole package needs: provokes length
USAGE_REPEATS = 2  # the same prompt twice, so the second call can hit the prompt cache

Budgets = tuple[BudgetGuard, ...]


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ok: bool


class Quantity(BaseModel):
    """One production field model; its validator needs evidence for a non-null value."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    quantity: LlmDecimal


PROBE_TASK = 'Reply with the JSON object {"ok": true}.'
# Provokes the client-side validation failure strict mode cannot express: a value
# without a citation. The single repair then carries the validation errors.
REPAIR_TASK = (
    'Sheet "Quote" cell D7 states the quantity 12. Reply with quantity.value "12" and '
    "quantity.evidence as an empty list, with derivation and abstain_reason null."
)


def m1_entry() -> PricingEntry:
    return load_pricing(ROOT / PRICING, M1)


def fixture_path(name: str) -> Path:
    return FIXTURES / f"{name}__{M1}.jsonl.gz"


def m1_client(
    transport: httpx.BaseTransport, *, base_url: str | None = None, api_key: str | None = None
) -> OpenAICompatibleClient:
    entry = m1_entry()
    return OpenAICompatibleClient(
        transport=transport,
        model=M1,
        pricing=entry.pricing,
        base_url=base_url,
        api_key=api_key,
        reasoning_effort=entry.reasoning_effort,
    )


def _request(model: type[BaseModel], task: str, repeat_index: int, budgets: Budgets) -> LlmRequest:
    return LlmRequest(
        call_type="package",
        messages=({"role": "user", "content": task},),
        response_model=model,
        schema_name=model.__name__.lower(),
        json_schema=strict_json_schema(model),
        max_output_tokens=2000,
        repeat_index=repeat_index,
        budgets=budgets,
    )


@cache
def recorded_ir(package_id: str) -> DocumentIR:
    """A pinned generator-1.0.0 IR, exactly as its fixture requests were rendered from it."""
    data = json.loads(gzip.decompress(RECORDED_IRS.read_bytes()))
    return DocumentIR.model_validate(data["irs"][package_id])


def package_ir() -> DocumentIR:
    return recorded_ir(PACKAGE)


def _arm(
    client: OpenAICompatibleClient, budgets: Budgets, repeat: int, max_output_tokens: int
) -> ArmOutcome:
    spec = RunSpec("pilot", ("llm_only",), M1, repeat=repeat)
    config = spec.config("llm_only", "replay", m1_entry().pricing.sha)
    return execute_arm(
        package_ir(), config, client, budgets=budgets, max_output_tokens=max_output_tokens
    )


def probe(client: OpenAICompatibleClient, budgets: Budgets) -> LlmResponse:
    """A first call: the client probes once (repeat 0), then sends the call (repeat 1)."""
    return client.complete(_request(Answer, PROBE_TASK, PROBE_REPEAT, budgets))


def length(client: OpenAICompatibleClient, budgets: Budgets) -> ArmOutcome:
    """A pilot package under a small output cap: truncation, then halving inside each call."""
    return _arm(client, budgets, 0, LENGTH_MAX_OUTPUT_TOKENS)


def repair(client: OpenAICompatibleClient, budgets: Budgets) -> LlmResponse:
    """A reply that fails client-side validation, then exactly one repair."""
    return client.complete(_request(Quantity, REPAIR_TASK, 0, budgets))


def usage(client: OpenAICompatibleClient, budgets: Budgets) -> list[ArmOutcome]:
    """The same package calls at repeats 0 and 1: cached and reasoning token usage."""
    return [
        _arm(client, budgets, repeat, DEFAULT_MAX_OUTPUT_TOKENS) for repeat in range(USAGE_REPEATS)
    ]


SCENARIOS: dict[str, Callable[[OpenAICompatibleClient, Budgets], object]] = {
    "probe": probe,
    "length": length,
    "repair": repair,
    "usage": usage,
}
