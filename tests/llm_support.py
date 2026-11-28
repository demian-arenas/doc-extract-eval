"""Transport fault injection and sentinels for adapter control-flow tests.

Nothing here fabricates model output: scripted responses are empty-bodied HTTP
statuses or transport exceptions, which is all ADR-002 §3 allows to be injected.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal

import httpx
from pydantic import BaseModel, ConfigDict

from doc_extract_eval.llm.budget import BudgetGuard, Pricing
from doc_extract_eval.llm.client import LlmRequest
from doc_extract_eval.llm.openai_compatible import OpenAICompatibleClient
from doc_extract_eval.llm.strict import strict_json_schema

PRICING = Pricing(
    model="fixture-model",
    input_per_1m=Decimal("0.10"),
    cached_input_per_1m=Decimal("0.025"),
    output_per_1m=Decimal("0.50"),
)
SECRET = "fixture-credential-never-recorded"  # noqa: S105 - a sentinel, not a credential

Step = int | tuple[int, dict[str, str]] | type[httpx.TransportError]


class Scripted(httpx.BaseTransport):
    """Answer each request with the next scripted status (empty body) or exception."""

    def __init__(self, steps: Iterable[Step]) -> None:
        self.steps = list(steps)
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self.steps:
            raise AssertionError("the script ran out: an unexpected extra request was sent")
        step = self.steps.pop(0)
        if isinstance(step, type):
            raise step("injected transport fault", request=request)
        status, headers = step if isinstance(step, tuple) else (step, {})
        return httpx.Response(status, headers=headers, content=b"", request=request)


class Sentinel(httpx.BaseTransport):
    """Fails the test if any request reaches it."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"no request may reach the transport, got {request.url}")


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ok: bool


def make_request(budget: Decimal | None = Decimal(1), repeat_index: int = 0) -> LlmRequest:
    budgets = () if budget is None else (BudgetGuard(budget),)
    return LlmRequest(
        call_type="package",
        messages=({"role": "system", "content": "control-flow test"},),
        response_model=Answer,
        schema_name="answer",
        json_schema=strict_json_schema(Answer),
        max_output_tokens=64,
        repeat_index=repeat_index,
        budgets=budgets,
    )


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def client(
    transport: httpx.BaseTransport,
    *,
    sleeps: Sleeps | None = None,
    base_url: str | None = "https://provider.example/v1",
    api_key: str | None = SECRET,
) -> OpenAICompatibleClient:
    return OpenAICompatibleClient(
        transport=transport,
        model=PRICING.model,
        pricing=PRICING,
        base_url=base_url,
        api_key=api_key,
        sleep=sleeps or Sleeps(),
        rand=lambda: 0.5,
        clock=lambda: 0.0,
    )
