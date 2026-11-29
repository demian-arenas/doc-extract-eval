"""The provider-neutral `LlmClient` protocol and its request/response types (SPEC §5.5)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, JsonValue

from doc_extract_eval.domain.models import Usage

from .budget import BudgetGuard

DEFAULT_MAX_OUTPUT_TOKENS = 16000
CallType = Literal["package", "rows", "amendments"]
Outcome = Literal[
    "ok", "truncated", "schema_invalid", "provider_error", "budget_exceeded", "refused"
]
StructuredOutputMode = Literal["json_schema", "json_object", "none"]


class ProviderAuthError(RuntimeError):
    """A 401 or 403 from the provider; the whole run aborts. Never carries credentials."""

    code = "provider.auth_failed"

    def __init__(self, status_code: int) -> None:
        super().__init__(f"{self.code}: the provider answered HTTP {status_code}")
        self.status_code = status_code


class PricingRequiredError(ValueError):
    """An LLM client cannot start without prices for the requested model."""

    code = "provider.pricing_missing"

    def __init__(self, model: str) -> None:
        super().__init__(f"{self.code}: no pricing for model {model!r}; live refuses to start")


class ProviderCapabilities(BaseModel):
    """What the capability probe learned; stamped into every evaluation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    strict_json_schema: bool
    json_object_fallback: bool
    reports_cached_tokens: bool
    reports_reasoning_tokens: bool
    model_returned: str | None
    structured_output_mode: StructuredOutputMode


@dataclass(frozen=True)
class LlmRequest:
    call_type: CallType
    messages: tuple[Mapping[str, str], ...]
    response_model: type[BaseModel]
    schema_name: str
    json_schema: dict[str, JsonValue]
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    repeat_index: int = 0
    budgets: tuple[BudgetGuard, ...] = field(default=(), compare=False)


@dataclass(frozen=True)
class CallRecord:
    """One HTTP exchange as accounted: the probe, the call, or its repair."""

    kind: Literal["probe", "call", "repair"]
    status_code: int | None
    attempts: int
    usage: Usage
    cost_usd: Decimal
    latency_ms: int  # recorded provider latency in replay, measured in live
    local_latency_ms: int
    model_returned: str | None
    finish_reason: str | None = None  # the first choice's finish_reason, when the reply has one


@dataclass(frozen=True)
class LlmResponse:
    """A call's outcome; ``invalid_outputs`` keeps every reply text that failed validation.

    The caller can salvage the individually valid parts of those replies (SPEC §5.5).
    """

    outcome: Outcome
    payload: BaseModel | None
    calls: tuple[CallRecord, ...]
    detail: str | None = None
    invalid_outputs: tuple[str, ...] = ()


class LlmClient(Protocol):
    def complete(self, request: LlmRequest) -> LlmResponse: ...

    @property
    def capabilities(self) -> ProviderCapabilities | None: ...
