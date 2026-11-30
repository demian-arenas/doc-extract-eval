"""Cassette-recordable System One (Jev) HTTP decision client (ADR-004).

Posts typed decision questions (``choice``, ``noul``, ``score``) against
``POST {base_url}/v1/systemone`` (compatible with OpenRouter's System One
endpoint ``https://openrouter.ai/api/v1/systemone`` and direct TypeSafe AI
endpoints). Uses the shared `httpx` cassette transports (`ReplayTransport` /
`RecordingTransport`) keyed by ``(endpoint="/v1/systemone", body, repeat_index)``
so every exploratory evaluation replays offline at zero cost.
"""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

import httpx
from pydantic import JsonValue

from doc_extract_eval.domain.models import SYSTEMONE_ENDPOINT

from .budget import BudgetGuard, Pricing, cost_usd, worst_case_usd
from .cassette import (
    ATTEMPTS_EXTENSION,
    EXTENSION,
    LATENCY_EXTENSION,
    ReplayedTransportError,
)
from .client import CallRecord, Outcome, ProviderAuthError
from .retry import (
    CONNECT_TIMEOUT_S,
    MAX_ATTEMPTS,
    READ_TIMEOUT_S,
    Disposition,
    backoff_delay,
    classify,
    is_terminal,
    parse_retry_after,
)
from .usage import ZERO_USAGE, systemone_usage


@dataclass(frozen=True)
class ChoiceQuestion:
    """Closed-enum classification question returning calibrated option probabilities."""

    instructions: str
    criteria: Mapping[str, str]

    def to_payload(self) -> dict[str, JsonValue]:
        return {
            "type": "choice",
            "instructions": self.instructions,
            "criteria": dict(self.criteria),
        }


@dataclass(frozen=True)
class NoulQuestion:
    """Calibrated yes/no probability question (0.0 to 1.0)."""

    instructions: str
    criteria: str | None = None

    def to_payload(self) -> dict[str, JsonValue]:
        payload: dict[str, JsonValue] = {
            "type": "noul",
            "instructions": self.instructions,
        }
        if self.criteria is not None:
            payload["criteria"] = self.criteria
        return payload


@dataclass(frozen=True)
class ScoreQuestion:
    """Ordered rubric rating question."""

    instructions: str
    criteria: tuple[str, ...]

    def to_payload(self) -> dict[str, JsonValue]:
        return {
            "type": "score",
            "instructions": self.instructions,
            "criteria": list(self.criteria),
        }


SystemOneQuestion = ChoiceQuestion | NoulQuestion | ScoreQuestion


@dataclass(frozen=True)
class ChoiceAnswer:
    choice: str
    probabilities: Mapping[str, Decimal]
    confidence: Decimal


@dataclass(frozen=True)
class NoulAnswer:
    probability: Decimal


@dataclass(frozen=True)
class ScoreAnswer:
    score: Decimal
    probabilities: Mapping[str, Decimal]
    confidence: Decimal


SystemOneAnswer = ChoiceAnswer | NoulAnswer | ScoreAnswer


@dataclass(frozen=True)
class SystemOneRequest:
    state: str
    questions: Mapping[str, SystemOneQuestion]
    repeat_index: int = 0
    budgets: tuple[BudgetGuard, ...] = field(default=(), compare=False)


@dataclass(frozen=True)
class SystemOneResponse:
    outcome: Outcome
    answers: Mapping[str, SystemOneAnswer]
    calls: tuple[CallRecord, ...]
    model_returned: str | None = None
    detail: str | None = None


class SystemOneClient(Protocol):
    def decide(self, request: SystemOneRequest) -> SystemOneResponse: ...


def _to_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str | Decimal):
        return None
    try:
        dec = Decimal(str(value))
    except InvalidOperation:
        return None
    return dec if dec.is_finite() else None


def _parse_answer(raw: Any) -> SystemOneAnswer | None:
    if not isinstance(raw, dict):
        return None
    kind = raw.get("type")
    if kind == "noul":
        prob = _to_decimal(raw.get("noul"))
        return None if prob is None else NoulAnswer(probability=prob)
    if kind == "choice":
        choice = raw.get("choice")
        conf = _to_decimal(raw.get("confidence"))
        probs_raw = raw.get("probabilities")
        if not isinstance(choice, str) or conf is None or not isinstance(probs_raw, dict):
            return None
        probs: dict[str, Decimal] = {}
        for k, v in probs_raw.items():
            dec = _to_decimal(v)
            if not isinstance(k, str) or dec is None:
                return None
            probs[k] = dec
        return ChoiceAnswer(choice=choice, probabilities=probs, confidence=conf)
    if kind == "score":
        score = _to_decimal(raw.get("score"))
        conf = _to_decimal(raw.get("confidence"))
        probs_raw = raw.get("probabilities")
        if score is None or conf is None or not isinstance(probs_raw, dict):
            return None
        probs = {}
        for k, v in probs_raw.items():
            dec = _to_decimal(v)
            if not isinstance(k, str) or dec is None:
                return None
            probs[k] = dec
        return ScoreAnswer(score=score, probabilities=probs, confidence=conf)
    return None


def _reserve_all(guards: Sequence[BudgetGuard], worst_case: Decimal) -> bool:
    reserved: list[BudgetGuard] = []
    for guard in guards:
        if not guard.try_reserve(worst_case):
            for done in reserved:
                done.settle(worst_case, Decimal(0))
            return False
        reserved.append(guard)
    return True


def _settle_all(guards: Sequence[BudgetGuard], worst_case: Decimal, actual: Decimal) -> None:
    for guard in guards:
        guard.settle(worst_case, actual)


class HttpSystemOneClient:
    """Direct HTTP client for System One decision endpoints, cassette-compatible via `httpx`."""

    def __init__(
        self,
        *,
        transport: httpx.BaseTransport,
        model: str,
        pricing: Pricing,
        base_url: str = "https://openrouter.ai/api",
        api_key: str | None = None,
        provider_model: str | None = None,
        http_referer: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        rand: Callable[[], float] = random.random,
    ) -> None:
        self.model = model
        self.provider_model = provider_model or model
        self.pricing = pricing
        self._url = f"{base_url.rstrip('/')}{SYSTEMONE_ENDPOINT}"
        self._sleep = sleep
        self._clock = clock
        self._rand = rand
        headers = {"Content-Type": "application/json"}
        if http_referer:
            headers["HTTP-Referer"] = http_referer
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._http = httpx.Client(
            transport=transport,
            headers=headers,
            timeout=httpx.Timeout(READ_TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
        )

    def close(self) -> None:
        self._http.close()

    def decide(self, request: SystemOneRequest) -> SystemOneResponse:
        if not request.questions:
            return SystemOneResponse(outcome="ok", answers={}, calls=())
        body: dict[str, JsonValue] = {
            "model": self.provider_model,
            "state": request.state,
            "questions": {
                qid: question.to_payload() for qid, question in sorted(request.questions.items())
            },
        }
        content = json.dumps(
            body, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        # Bound worst-case output tokens too in case a System One pricing has output_per_1m > 0.
        max_out = max(256, 64 * len(request.questions))
        worst = worst_case_usd(len(content), max_out, self.pricing)
        if not _reserve_all(request.budgets, worst):
            return SystemOneResponse(
                outcome="budget_exceeded",
                answers={},
                calls=(),
                detail="systemone call exceeds remaining budget",
            )
        actual = Decimal(0)
        try:
            response, actual = self._send(content, request.repeat_index, worst)
            return response
        finally:
            _settle_all(request.budgets, worst, actual)

    def _send(
        self,
        content: bytes,
        repeat_index: int,
        worst: Decimal,
    ) -> tuple[SystemOneResponse, Decimal]:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            started = self._clock()
            try:
                response = self._http.post(
                    self._url,
                    content=content,
                    extensions={
                        EXTENSION: {
                            "repeat_index": repeat_index,
                            "attempt": attempt,
                            "endpoint": SYSTEMONE_ENDPOINT,
                        }
                    },
                )
            except ReplayedTransportError as exc:
                local_ms = max(int((self._clock() - started) * 1000), 0)
                record = CallRecord(
                    kind="call",
                    status_code=None,
                    attempts=exc.attempts,
                    usage=ZERO_USAGE,
                    cost_usd=Decimal(0),
                    latency_ms=0,
                    local_latency_ms=local_ms,
                    model_returned=None,
                )
                return (
                    SystemOneResponse(
                        outcome="provider_error",
                        answers={},
                        calls=(record,),
                        detail=exc.error,
                    ),
                    Decimal(0),
                )
            except httpx.TransportError as exc:
                disposition = classify(type(exc))
                if not is_terminal(disposition, attempt):
                    self._sleep(backoff_delay(attempt, self._rand()))
                    continue
                local_ms = max(int((self._clock() - started) * 1000), 0)
                record = CallRecord(
                    kind="call",
                    status_code=None,
                    attempts=attempt,
                    usage=ZERO_USAGE,
                    cost_usd=Decimal(0),
                    latency_ms=local_ms,
                    local_latency_ms=local_ms,
                    model_returned=None,
                )
                return (
                    SystemOneResponse(
                        outcome="provider_error",
                        answers={},
                        calls=(record,),
                        detail=type(exc).__name__,
                    ),
                    Decimal(0),
                )

            local_ms = max(int((self._clock() - started) * 1000), 0)
            replayed_attempts = response.extensions.get(ATTEMPTS_EXTENSION)
            replayed_latency = response.extensions.get(LATENCY_EXTENSION)
            attempts = replayed_attempts if isinstance(replayed_attempts, int) else attempt
            latency_ms = replayed_latency if isinstance(replayed_latency, int) else local_ms
            disposition = classify(response.status_code)
            if disposition is Disposition.AUTH_ABORT:
                raise ProviderAuthError(response.status_code)
            if replayed_attempts is None and not is_terminal(disposition, attempt):
                retry_after = parse_retry_after(response.headers.get("retry-after"))
                self._sleep(backoff_delay(attempt, self._rand(), retry_after))
                continue

            try:
                raw: Any = response.json()
            except ValueError:
                raw = None
            parsed_usage = systemone_usage(raw) if isinstance(raw, dict) else None
            usage = parsed_usage or ZERO_USAGE
            # Charge worst-case budget on a 200 OK omitting usage so the hard spend cap holds.
            usd = (
                worst
                if parsed_usage is None and disposition is Disposition.SUCCESS
                else cost_usd(usage, self.pricing)
            )
            model_returned = (
                raw.get("model")
                if isinstance(raw, dict) and isinstance(raw.get("model"), str)
                else None
            )
            record = CallRecord(
                kind="call",
                status_code=response.status_code,
                attempts=attempts,
                usage=usage,
                cost_usd=usd,
                latency_ms=latency_ms,
                local_latency_ms=local_ms,
                model_returned=model_returned,
            )
            if disposition is not Disposition.SUCCESS or not isinstance(raw, dict):
                return (
                    SystemOneResponse(
                        outcome="provider_error",
                        answers={},
                        calls=(record,),
                        model_returned=model_returned,
                        detail=f"HTTP {response.status_code}",
                    ),
                    usd,
                )
            answers_raw = raw.get("answers")
            if not isinstance(answers_raw, dict):
                return (
                    SystemOneResponse(
                        outcome="schema_invalid",
                        answers={},
                        calls=(record,),
                        model_returned=model_returned,
                        detail="missing answers object",
                    ),
                    usd,
                )
            parsed: dict[str, SystemOneAnswer] = {}
            for qid, ans in answers_raw.items():
                val = _parse_answer(ans)
                if val is None:
                    return (
                        SystemOneResponse(
                            outcome="schema_invalid",
                            answers={},
                            calls=(record,),
                            model_returned=model_returned,
                            detail=f"malformed answer for {qid!r}",
                        ),
                        usd,
                    )
                parsed[str(qid)] = val
            return (
                SystemOneResponse(
                    outcome="ok",
                    answers=parsed,
                    calls=(record,),
                    model_returned=model_returned,
                ),
                usd,
            )
        raise AssertionError("unreachable")
