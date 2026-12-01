"""The provider-neutral `openai_compatible` adapter over an injected `httpx` transport.

The code path above the transport is identical in live, recording, and replay
modes (SPEC §5.5): capability probe, hard budget guard, retry loop driven by the
pure `classify`, usage-only cost accounting, `finish_reason=length` reporting,
and exactly one bounded repair on a schema-validation failure. Every reply that
fails validation is returned in `LlmResponse.invalid_outputs`, so the caller can
salvage its valid parts. Truncation splitting is the caller's job, because only
the caller knows the call's units.
"""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal, cast

import httpx
from pydantic import BaseModel, JsonValue, ValidationError

from doc_extract_eval.domain.canonical import canonical_json
from doc_extract_eval.domain.models import CASSETTE_ENDPOINT, Usage

from .budget import BudgetGuard, Pricing, cost_usd, worst_case_usd
from .cassette import ATTEMPTS_EXTENSION, EXTENSION, LATENCY_EXTENSION, ReplayedTransportError
from .client import (
    CallRecord,
    LlmRequest,
    LlmResponse,
    Outcome,
    PricingRequiredError,
    ProviderAuthError,
    ProviderCapabilities,
    StructuredOutputMode,
)
from .retry import (
    CONNECT_TIMEOUT_S,
    READ_TIMEOUT_S,
    Disposition,
    backoff_delay,
    classify,
    is_terminal,
    may_be_billed,
    parse_retry_after,
)
from .usage import REPORT_PROBES, USAGE_MAPPERS, ZERO_USAGE

# Replay needs no endpoint: a `.invalid` host never resolves, and keys never include it.
UNSET_BASE_URL: Final = "https://llm.invalid"
PROBE_MAX_TOKENS: Final = 32
PROBE_REASONING_MAX_TOKENS: Final = 512
PROBE_PROMPT: Final = 'Reply with the JSON object {"ok": true} and nothing else.'
PROBE_SCHEMA: Final[dict[str, JsonValue]] = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}
REPAIR_ERRORS_LIMIT: Final = 2000
REPAIR_TEMPLATE: Final = (
    "Your previous reply did not validate against the required JSON Schema.\n"
    "Validation errors:\n{errors}\n"
    "Reply again with only a corrected JSON object that validates. Keep every value "
    "you can cite; use null with an abstain_reason where you cannot."
)
SCHEMA_HINT_TEMPLATE: Final = (
    "Reply with only a JSON object that validates against this JSON Schema:\n{schema}"
)
ADAPTER_TEMPLATES: Final = (PROBE_PROMPT, REPAIR_TEMPLATE, SCHEMA_HINT_TEMPLATE)
_PROBE_UNSUPPORTED = frozenset({400, 404, 415, 422})

Exchange = tuple[Literal["ok", "budget_exceeded", "provider_error"], CallRecord | None, JsonValue]


@dataclass(frozen=True)
class _Probe:
    capabilities: ProviderCapabilities | None
    failure: Outcome | None


def validation_errors(exc: ValidationError) -> str:
    """Validation errors as compact JSON lines (no input values), truncated to 2,000 chars."""
    lines = [
        json.dumps(
            {"loc": [str(part) for part in error["loc"]], "msg": error["msg"]}, ensure_ascii=False
        )
        for error in exc.errors(include_url=False, include_input=False)
    ]
    return "\n".join(lines)[:REPAIR_ERRORS_LIMIT]


def after_validation_failure(
    kind: Literal["call", "repair"],
) -> Literal["repair", "schema_invalid"]:
    """The single-repair bound: a failed call gets one repair, a failed repair abstains."""
    return "repair" if kind == "call" else "schema_invalid"


def repair_messages(
    messages: tuple[Mapping[str, str], ...], invalid_output: str, errors: str
) -> tuple[Mapping[str, str], ...]:
    """The single repair request: original messages, the invalid output, and its errors."""
    return (
        *messages,
        {"role": "assistant", "content": invalid_output},
        {"role": "user", "content": REPAIR_TEMPLATE.format(errors=errors[:REPAIR_ERRORS_LIMIT])},
    )


def _message(payload: JsonValue) -> tuple[str | None, Mapping[str, JsonValue]] | None:
    if not isinstance(payload, dict):
        return None
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None
    finish = choices[0].get("finish_reason")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        return None
    return (finish if isinstance(finish, str) else None), message


def _reserve_all(budgets: tuple[BudgetGuard, ...], worst: Decimal) -> bool:
    """Reserve ``worst`` in every guard, or in none of them."""
    reserved: list[BudgetGuard] = []
    for guard in budgets:
        if not guard.try_reserve(worst):
            for prev in reserved:
                prev.settle(worst, Decimal(0))
            return False
        reserved.append(guard)
    return True


class OpenAICompatibleClient:
    """`LlmClient` for any `/chat/completions` endpoint, over an injected transport."""

    def __init__(
        self,
        *,
        transport: httpx.BaseTransport,
        model: str,
        pricing: Pricing | None,
        base_url: str | None = None,
        api_key: str | None = None,
        reasoning_effort: str | None = None,
        reasoning_format: Literal["openai", "openrouter"] = "openai",
        provider_model: str | None = None,
        max_tokens_param: Literal["max_completion_tokens", "max_tokens"] = "max_completion_tokens",
        usage_dialect: str = "openai",
        initial_capabilities: ProviderCapabilities | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rand: Callable[[], float] = random.random,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if pricing is None or pricing.model != model:
            raise PricingRequiredError(model)
        self.model = model
        # The provider's routing ID (for example an OpenRouter `vendor/model` slug) goes in the
        # request body; ``model`` stays the clean ID that names pricing, runs, and cassettes.
        self.provider_model = provider_model or model
        self.pricing = pricing
        self.reasoning_effort = reasoning_effort
        self.reasoning_format = reasoning_format
        self.max_tokens_param = max_tokens_param
        self._usage = USAGE_MAPPERS[usage_dialect]
        self._reports = REPORT_PROBES[usage_dialect]
        self._sleep = sleep
        self._rand = rand
        self._clock = clock
        headers = {"content-type": "application/json"}
        if api_key:
            headers["authorization"] = f"Bearer {api_key}"
        self._http = httpx.Client(
            transport=transport,
            base_url=(base_url or UNSET_BASE_URL).rstrip("/"),
            headers=headers,
            timeout=httpx.Timeout(READ_TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
        )
        self._probe: _Probe | None = (
            _Probe(initial_capabilities, None) if initial_capabilities is not None else None
        )

    def close(self) -> None:
        self._http.close()

    @property
    def capabilities(self) -> ProviderCapabilities | None:
        return None if self._probe is None else self._probe.capabilities

    # --- One HTTP exchange with retries and budget --------------------------------------------

    def _exchange(
        self,
        body: dict[str, JsonValue],
        *,
        repeat_index: int,
        budgets: tuple[BudgetGuard, ...],
        kind: Literal["probe", "call", "repair"],
        max_output_tokens: int,
    ) -> Exchange:
        """POST ``body`` with retries; every attempt reserves its own worst case (SPEC §5.5).

        An attempt settles at its usage cost when the provider reports usage. Without
        usage it fails closed: an attempt that may have been billed upstream (a success
        without usage, a 5xx, or a transport failure after the connection opened) stays
        fenced at its worst case; only a 4xx rejection or a failure before transmission
        is released. The record's ``cost_usd`` is the sum charged across all attempts.
        """
        content = canonical_json(body)
        worst = worst_case_usd(len(content), max_output_tokens, self.pricing)
        charged_before = Decimal(0)  # settled by earlier attempts of this exchange
        attempt = 0
        started = self._clock()
        while True:
            attempt += 1
            if not _reserve_all(budgets, worst):
                if attempt == 1:
                    return "budget_exceeded", None, None
                record = self._record(kind, None, attempt - 1, started, cost=charged_before)
                return "budget_exceeded", record, None
            charge = worst  # fail closed: anything unexpected below keeps the fence
            try:
                request = self._http.build_request(
                    "POST",
                    CASSETTE_ENDPOINT,
                    content=content,
                    extensions={EXTENSION: {"repeat_index": repeat_index, "attempt": attempt}},
                )
                started = self._clock()
                try:
                    response = self._http.send(request)
                except ReplayedTransportError as exc:
                    charge = worst if may_be_billed(exc.error) else Decimal(0)
                    record = self._record(
                        kind, None, exc.attempts, started, cost=charged_before + charge
                    )
                    return "provider_error", record, None
                except httpx.TransportError as exc:
                    charge = worst if may_be_billed(type(exc)) else Decimal(0)
                    if is_terminal(classify(type(exc)), attempt):
                        record = self._record(
                            kind, None, attempt, started, cost=charged_before + charge
                        )
                        return "provider_error", record, None
                    self._sleep(backoff_delay(attempt, self._rand()))
                    continue
                replayed = response.extensions.get(ATTEMPTS_EXTENSION)
                disposition = classify(response.status_code)
                try:
                    payload = cast(JsonValue, json.loads(response.content))
                except ValueError:
                    payload = None
                usage = self._usage(payload) if isinstance(payload, dict) else None
                if usage is not None:
                    charge = cost_usd(usage, self.pricing)
                elif not may_be_billed(response.status_code):
                    charge = Decimal(0)
                if disposition is Disposition.AUTH_ABORT:
                    raise ProviderAuthError(response.status_code)
                if replayed is None and not is_terminal(disposition, attempt):
                    retry_after = parse_retry_after(response.headers.get("retry-after"))
                    self._sleep(backoff_delay(attempt, self._rand(), retry_after))
                    continue
                ok = disposition is Disposition.SUCCESS and isinstance(payload, dict)
                recorded = response.extensions.get(LATENCY_EXTENSION)
                parsed = _message(payload)
                record = self._record(
                    kind,
                    response.status_code,
                    replayed if isinstance(replayed, int) else attempt,
                    started,
                    usage=usage or ZERO_USAGE,
                    cost=charged_before + charge,
                    recorded_ms=recorded if isinstance(recorded, int) else None,
                    model=payload.get("model") if isinstance(payload, dict) else None,
                    finish_reason=None if parsed is None else parsed[0],
                )
                return ("ok" if ok else "provider_error"), record, payload
            finally:
                for guard in budgets:
                    guard.settle(worst, charge)
                charged_before += charge

    def _record(
        self,
        kind: Literal["probe", "call", "repair"],
        status: int | None,
        attempts: int,
        started: float,
        *,
        usage: Usage = ZERO_USAGE,
        cost: Decimal = Decimal(0),
        recorded_ms: int | None = None,
        model: JsonValue = None,
        finish_reason: str | None = None,
    ) -> CallRecord:
        local_ms = max(int((self._clock() - started) * 1000), 0)
        return CallRecord(
            kind=kind,
            status_code=status,
            attempts=attempts,
            usage=usage,
            cost_usd=cost,
            latency_ms=local_ms if recorded_ms is None else recorded_ms,
            local_latency_ms=local_ms,
            model_returned=model if isinstance(model, str) else None,
            finish_reason=finish_reason,
        )

    # --- Capability probe ------------------------------------------------------------------

    def _probe_body(
        self, mode: Literal["json_schema", "json_object"], max_tokens: int = PROBE_MAX_TOKENS
    ) -> dict[str, JsonValue]:
        response_format: dict[str, JsonValue] = (
            {
                "type": "json_schema",
                "json_schema": {"name": "probe", "strict": True, "schema": PROBE_SCHEMA},
            }
            if mode == "json_schema"
            else {"type": "json_object"}
        )
        return self._base_body(
            [{"role": "user", "content": PROBE_PROMPT}], max_tokens, response_format
        )

    @staticmethod
    def _probe_ok(payload: JsonValue) -> bool:
        parsed = _message(payload)
        if parsed is None or not isinstance(parsed[1].get("content"), str):
            return False
        try:
            return bool(json.loads(cast(str, parsed[1]["content"])) == {"ok": True})
        except ValueError:
            return False

    def _ensure_probe(self, budgets: tuple[BudgetGuard, ...]) -> tuple[_Probe, list[CallRecord]]:
        """Probe once per client (one base URL and model), always with repeat_index 0.

        A probe refused by the budget is not cached, so a later call may still probe.
        """
        if self._probe is not None:
            return self._probe, []
        records: list[CallRecord] = []
        mode: StructuredOutputMode = "none"
        strict = fallback = False
        payload: JsonValue = None
        for candidate in ("json_schema", "json_object"):
            outcome, record, answer = self._exchange(
                self._probe_body(candidate, PROBE_MAX_TOKENS),
                repeat_index=0,
                budgets=budgets,
                kind="probe",
                max_output_tokens=PROBE_MAX_TOKENS,
            )
            if record is not None:
                records.append(record)
            if outcome == "budget_exceeded":
                return _Probe(None, "budget_exceeded"), records
            assert record is not None
            if outcome == "ok" and not self._probe_ok(answer) and record.finish_reason == "length":
                # Reasoning models can spend all 32 probe tokens on internal thinking; retry once
                # with a larger token ceiling before concluding structured outputs are unsupported.
                outcome, record, answer = self._exchange(
                    self._probe_body(candidate, PROBE_REASONING_MAX_TOKENS),
                    repeat_index=0,
                    budgets=budgets,
                    kind="probe",
                    max_output_tokens=PROBE_REASONING_MAX_TOKENS,
                )
                if record is not None:
                    records.append(record)
                if outcome == "budget_exceeded":
                    return _Probe(None, "budget_exceeded"), records
                assert record is not None
            if outcome == "ok" and self._probe_ok(answer):
                payload = answer
                mode = candidate
                strict, fallback = candidate == "json_schema", candidate == "json_object"
                break
            if outcome == "ok" or record.status_code in _PROBE_UNSUPPORTED:
                payload = answer if payload is None else payload
                continue  # this structured mode is unsupported; try the next one
            self._probe = _Probe(None, "provider_error")
            return self._probe, records
        cached, reasoning = self._reports(payload) if isinstance(payload, dict) else (False, False)
        model = payload.get("model") if isinstance(payload, dict) else None
        self._probe = _Probe(
            ProviderCapabilities(
                strict_json_schema=strict,
                json_object_fallback=fallback,
                reports_cached_tokens=cached,
                reports_reasoning_tokens=reasoning,
                model_returned=model if isinstance(model, str) else None,
                structured_output_mode=mode,
            ),
            None,
        )
        return self._probe, records

    # --- Calls -------------------------------------------------------------------------------

    def _base_body(
        self,
        messages: list[dict[str, str]],
        max_output_tokens: int,
        response_format: dict[str, JsonValue] | None,
    ) -> dict[str, JsonValue]:
        body: dict[str, JsonValue] = {
            "model": self.provider_model,
            "messages": cast(JsonValue, messages),
            self.max_tokens_param: max_output_tokens,
        }
        if response_format is not None:
            body["response_format"] = response_format
        if self.reasoning_effort is not None:
            if self.reasoning_format == "openrouter":
                body["reasoning"] = {"effort": self.reasoning_effort}
            else:
                body["reasoning_effort"] = self.reasoning_effort
        return body

    def request_body(
        self,
        request: LlmRequest,
        messages: tuple[Mapping[str, str], ...],
        mode: StructuredOutputMode,
    ) -> dict[str, JsonValue]:
        """The exact JSON body for ``messages`` under a structured-output mode."""
        rendered = [dict(message) for message in messages]
        response_format: dict[str, JsonValue] | None = None
        if mode == "json_schema":
            response_format = {
                "type": "json_schema",
                "json_schema": {
                    "name": request.schema_name,
                    "strict": True,
                    "schema": request.json_schema,
                },
            }
        else:
            schema = canonical_json(request.json_schema).decode("utf-8")
            rendered.append({"role": "user", "content": SCHEMA_HINT_TEMPLATE.format(schema=schema)})
            if mode == "json_object":
                response_format = {"type": "json_object"}
        return self._base_body(rendered, request.max_output_tokens, response_format)

    def complete(self, request: LlmRequest) -> LlmResponse:
        probe, records = self._ensure_probe(request.budgets)
        if probe.failure is not None or probe.capabilities is None:
            return LlmResponse(probe.failure or "provider_error", None, tuple(records))
        mode = probe.capabilities.structured_output_mode
        messages = request.messages
        kind: Literal["call", "repair"] = "call"
        invalid: list[str] = []  # reply texts that failed validation, kept for salvage

        def done(
            outcome: Outcome, result: BaseModel | None = None, detail: str | None = None
        ) -> LlmResponse:
            return LlmResponse(outcome, result, tuple(records), detail, tuple(invalid))

        while True:
            outcome, record, payload = self._exchange(
                self.request_body(request, messages, mode),
                repeat_index=request.repeat_index,
                budgets=request.budgets,
                kind=kind,
                max_output_tokens=request.max_output_tokens,
            )
            if record is not None:
                records.append(record)
            if outcome != "ok":
                return done(outcome)
            parsed = _message(payload)
            if parsed is None:
                return done("provider_error", detail="malformed response")
            finish, message = parsed
            if finish == "length":
                return done("truncated")
            refusal = message.get("refusal")
            if (isinstance(refusal, str) and refusal) or finish == "content_filter":
                return done("refused")
            content = message.get("content")
            text = content if isinstance(content, str) else ""
            try:
                result = request.response_model.model_validate_json(text)
            except ValidationError as exc:
                invalid.append(text)
                if after_validation_failure(kind) == "schema_invalid":
                    return done("schema_invalid")
                messages = repair_messages(request.messages, text, validation_errors(exc))
                kind = "repair"
                continue
            return done("ok", result)


def response_model_of[M: BaseModel](response: LlmResponse, model: type[M]) -> M | None:
    """The typed payload of an ``ok`` response."""
    payload = response.payload
    return payload if isinstance(payload, model) else None
