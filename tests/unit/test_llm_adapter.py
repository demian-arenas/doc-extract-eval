"""Adapter control flow under transport fault injection (SPEC §5.5, AC #13, #14).

Every scripted response is an empty-bodied status or a transport exception;
no test fabricates model output.
"""

from __future__ import annotations

import dataclasses
import gzip
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue, ValidationError

from doc_extract_eval.domain.canonical import canonical_json
from doc_extract_eval.domain.models import Usage, cassette_key
from doc_extract_eval.llm.budget import BudgetGuard, Pricing, cost_usd, worst_case_usd
from doc_extract_eval.llm.cassette import (
    Cassette,
    CassetteMissError,
    RecordingTransport,
    ReplayedTransportError,
    ReplayTransport,
)
from doc_extract_eval.llm.client import LlmRequest, PricingRequiredError, ProviderAuthError
from doc_extract_eval.llm.openai_compatible import (
    REPAIR_ERRORS_LIMIT,
    OpenAICompatibleClient,
    after_validation_failure,
    repair_messages,
    validation_errors,
)
from doc_extract_eval.llm.retry import (
    MAX_ATTEMPTS,
    RETRY_STATUSES,
    Disposition,
    backoff_delay,
    classify,
    is_terminal,
    parse_retry_after,
)
from doc_extract_eval.llm.usage import openai_reports, openai_usage
from tests.llm_support import (
    PRICING,
    SECRET,
    Answer,
    Scripted,
    Sentinel,
    Sleeps,
    Step,
    client,
    make_request,
)

UNSUPPORTED = (400, 400)  # strict and json_object probes both refused: mode "none"


# --- Pure retry table -------------------------------------------------------------------------


@pytest.mark.parametrize("status", sorted(RETRY_STATUSES))
def test_transient_statuses_retry(status: int) -> None:
    assert classify(status) is Disposition.RETRY


@pytest.mark.parametrize("status", [401, 403])
def test_auth_statuses_abort(status: int) -> None:
    assert classify(status) is Disposition.AUTH_ABORT


@pytest.mark.parametrize("status", [400, 404, 409, 413, 415, 422, 501, 505])
def test_other_statuses_never_retry(status: int) -> None:
    assert classify(status) is Disposition.FAIL


@pytest.mark.parametrize("status", [200, 201, 204])
def test_success_statuses(status: int) -> None:
    assert classify(status) is Disposition.SUCCESS


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectTimeout,
        httpx.ReadTimeout,
        httpx.ReadError,
        httpx.WriteError,
        httpx.RemoteProtocolError,
    ],
)
def test_timeouts_and_resets_retry(error: type[httpx.TransportError]) -> None:
    assert classify(error) is Disposition.RETRY


@pytest.mark.parametrize(
    "error", [httpx.ConnectError, httpx.PoolTimeout, httpx.UnsupportedProtocol, ValueError]
)
def test_other_errors_never_retry(error: type[BaseException]) -> None:
    assert classify(error) is Disposition.FAIL


def test_terminal_attempts() -> None:
    assert not is_terminal(Disposition.RETRY, 1)
    assert not is_terminal(Disposition.RETRY, MAX_ATTEMPTS - 1)
    assert is_terminal(Disposition.RETRY, MAX_ATTEMPTS)
    assert is_terminal(Disposition.FAIL, 1)
    assert is_terminal(Disposition.SUCCESS, 1)


@given(st.integers(min_value=1, max_value=12), st.floats(min_value=0, max_value=1))
def test_backoff_is_full_jitter_under_the_cap(attempt: int, rand: float) -> None:
    ceiling = min(20.0, 2.0 ** (attempt - 1))
    assert backoff_delay(attempt, rand) == rand * ceiling
    assert 0 <= backoff_delay(attempt, rand) <= 20.0


def test_retry_after_is_honored_up_to_sixty_seconds() -> None:
    assert backoff_delay(1, 0.5, 7.0) == 7.0
    assert backoff_delay(1, 0.5, 300.0) == 60.0
    assert parse_retry_after("12") == 12.0
    assert parse_retry_after(None) is None
    assert parse_retry_after("soon") is None
    now = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)
    assert parse_retry_after("Sat, 28 Nov 2026 12:00:30 GMT", now) == 30.0


# --- Budget and usage ---------------------------------------------------------------------------


def test_worst_case_cost_formula() -> None:
    # ceil(3 / 2) = 2 prompt tokens at 0.10/1M plus 64 output tokens at 0.50/1M.
    assert worst_case_usd(3, 64, PRICING) == (
        Decimal(2) * Decimal("0.10") + 64 * Decimal("0.50")
    ) / Decimal(10**6)


def test_budget_guard_admits_up_to_the_limit() -> None:
    guard = BudgetGuard(Decimal("1.00"))
    assert guard.admits(Decimal("1.00"))
    guard.charge(Decimal("0.40"))
    assert guard.admits(Decimal("0.60"))
    assert not guard.admits(Decimal("0.6000001"))


def test_openai_usage_maps_cached_and_reasoning_tokens() -> None:
    body: dict[str, JsonValue] = {
        "usage": {
            "prompt_tokens": 1000,
            "completion_tokens": 200,
            "total_tokens": 1200,
            "prompt_tokens_details": {"cached_tokens": 400},
            "completion_tokens_details": {"reasoning_tokens": 50},
        }
    }
    usage = openai_usage(body)
    assert usage == Usage(
        prompt_tokens=1000, cached_prompt_tokens=400, completion_tokens=200, reasoning_tokens=50
    )
    # (1000 - 400) x 0.10 + 400 x 0.025 + 200 x 0.50, per 1M tokens.
    assert cost_usd(usage, PRICING) == Decimal("0.00017")
    assert openai_reports(body) == (True, True)


def test_unreported_cached_tokens_bill_at_full_input_price() -> None:
    usage = openai_usage({"usage": {"prompt_tokens": 1000, "completion_tokens": 0}})
    assert usage is not None
    assert usage.cached_prompt_tokens == 0
    assert cost_usd(usage, PRICING) == Decimal("0.0001")
    assert openai_reports({"usage": {"prompt_tokens": 1}}) == (False, False)


def test_missing_or_malformed_usage() -> None:
    assert openai_usage({}) is None
    assert openai_usage({"usage": "n/a"}) is None
    malformed = openai_usage({"usage": {"prompt_tokens": -3, "completion_tokens": True}})
    assert malformed == Usage(
        prompt_tokens=0, cached_prompt_tokens=0, completion_tokens=0, reasoning_tokens=0
    )


# --- Budget guard through the adapter ------------------------------------------------------------


def test_zero_budget_never_reaches_the_transport() -> None:
    response = client(Sentinel()).complete(make_request(Decimal(0)))
    assert response.outcome == "budget_exceeded"
    assert response.calls == ()


def test_budget_refusal_is_not_cached_as_a_probe() -> None:
    adapter = client(Scripted([*UNSUPPORTED, 400]))
    assert adapter.complete(make_request(Decimal(0))).outcome == "budget_exceeded"
    assert adapter.capabilities is None
    assert adapter.complete(make_request()).outcome == "provider_error"
    assert adapter.capabilities is not None


def test_live_refuses_to_start_without_pricing() -> None:
    with pytest.raises(PricingRequiredError, match=r"provider\.pricing_missing"):
        OpenAICompatibleClient(transport=Sentinel(), model="fixture-model", pricing=None)
    other = Pricing("another-model", Decimal(1), Decimal(1), Decimal(1))
    with pytest.raises(PricingRequiredError):
        OpenAICompatibleClient(transport=Sentinel(), model="fixture-model", pricing=other)


# --- Retries -------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", sorted(RETRY_STATUSES))
def test_persistent_transient_status_stops_after_three_attempts(status: int) -> None:
    script = Scripted([*UNSUPPORTED, status, status, status])
    sleeps = Sleeps()
    response = client(script, sleeps=sleeps).complete(make_request())
    assert response.outcome == "provider_error"
    call = response.calls[-1]
    assert (call.kind, call.attempts, call.status_code) == ("call", 3, status)
    assert sleeps.calls == [backoff_delay(1, 0.5), backoff_delay(2, 0.5)] == [0.5, 1.0]
    assert script.steps == []


@pytest.mark.parametrize(
    "error", [httpx.ConnectTimeout, httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError]
)
def test_persistent_timeouts_and_resets_stop_after_three_attempts(
    error: type[httpx.TransportError],
) -> None:
    script = Scripted([*UNSUPPORTED, error, error, error])
    response = client(script).complete(make_request())
    assert response.outcome == "provider_error"
    assert response.calls[-1].attempts == 3
    assert response.calls[-1].status_code is None


def test_non_retryable_error_is_not_retried() -> None:
    script = Scripted([*UNSUPPORTED, 503, 400])
    response = client(script).complete(make_request())
    assert response.outcome == "provider_error"
    assert (response.calls[-1].attempts, response.calls[-1].status_code) == (2, 400)


def test_connect_error_is_not_retried() -> None:
    script = Scripted([*UNSUPPORTED, httpx.ConnectError])
    assert client(script).complete(make_request()).calls[-1].attempts == 1


def test_retry_after_header_sets_the_delay() -> None:
    script = Scripted(
        [*UNSUPPORTED, (429, {"retry-after": "7"}), (429, {"retry-after": "300"}), 400]
    )
    sleeps = Sleeps()
    client(script, sleeps=sleeps).complete(make_request())
    assert sleeps.calls == [7.0, 60.0]


@pytest.mark.parametrize("status", [401, 403])
def test_auth_failure_aborts_without_leaking_the_key(status: int) -> None:
    with pytest.raises(ProviderAuthError, match=r"provider\.auth_failed") as caught:
        client(Scripted([status])).complete(make_request())
    assert SECRET not in str(caught.value)


# --- Per-attempt reservation and fencing (fail closed) -------------------------------------------


class CountingGuard(BudgetGuard):
    """A budget guard that counts reservations, so a test can see one per attempt."""

    reservations: int = 0

    def try_reserve(self, worst_case: Decimal) -> bool:
        admitted = super().try_reserve(worst_case)
        self.reservations += admitted
        return admitted


def call_worst_case(request: LlmRequest) -> Decimal:
    """The worst case of one call attempt under structured-output mode ``none``."""
    body = client(Sentinel()).request_body(request, request.messages, "none")
    return worst_case_usd(len(canonical_json(body)), request.max_output_tokens, PRICING)


def guarded_request(guard: BudgetGuard) -> LlmRequest:
    return dataclasses.replace(make_request(None), budgets=(guard,))


def test_each_retry_attempt_reserves_its_own_worst_case() -> None:
    guard = CountingGuard(Decimal(1))
    request = guarded_request(guard)
    worst = call_worst_case(request)
    response = client(Scripted([*UNSUPPORTED, httpx.ReadTimeout, 503, 400])).complete(request)
    assert response.outcome == "provider_error"
    assert guard.reservations == 2 + 3  # two probes, then one reservation per call attempt
    # The read timeout and the 503 may have been billed upstream; the 400 is a free rejection.
    assert guard.spent_usd == 2 * worst
    assert response.calls[-1].cost_usd == 2 * worst
    assert guard.remaining_usd == Decimal(1) - 2 * worst


def test_retry_stops_when_the_fenced_attempts_exhaust_the_budget() -> None:
    worst = call_worst_case(make_request())
    guard = BudgetGuard(worst + worst / 2)  # room for one fenced attempt, not two
    script = Scripted([*UNSUPPORTED, httpx.ReadTimeout])
    response = client(script).complete(guarded_request(guard))
    assert response.outcome == "budget_exceeded"
    assert script.steps == []  # the second attempt never reached the transport
    assert (response.calls[-1].attempts, response.calls[-1].cost_usd) == (1, worst)
    assert guard.spent_usd == worst


@pytest.mark.parametrize(
    "error", [httpx.ReadTimeout, httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError]
)
def test_transport_failure_after_sending_stays_fenced(error: type[httpx.TransportError]) -> None:
    guard = BudgetGuard(Decimal(1))
    request = guarded_request(guard)
    worst = call_worst_case(request)
    response = client(Scripted([*UNSUPPORTED, error, error, error])).complete(request)
    assert response.outcome == "provider_error"
    assert guard.spent_usd == 3 * worst  # never released to $0
    assert guard.remaining_usd == Decimal(1) - 3 * worst
    assert response.calls[-1].cost_usd == 3 * worst


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ConnectTimeout])
def test_failure_before_sending_releases_the_reservation(
    error: type[httpx.TransportError],
) -> None:
    guard = BudgetGuard(Decimal(1))
    attempts = 3 if classify(error) is Disposition.RETRY else 1
    steps: list[Step] = [*UNSUPPORTED, *[error] * attempts]
    response = client(Scripted(steps)).complete(guarded_request(guard))
    assert response.outcome == "provider_error"
    assert guard.spent_usd == 0
    assert guard.remaining_usd == Decimal(1)


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_server_error_stays_fenced(status: int) -> None:
    guard = BudgetGuard(Decimal(1))
    request = guarded_request(guard)
    worst = call_worst_case(request)
    client(Scripted([*UNSUPPORTED, status, status, status])).complete(request)
    assert guard.spent_usd == 3 * worst


@pytest.mark.parametrize("status", [400, 408, 422, 429])
def test_client_error_rejection_is_free(status: int) -> None:
    guard = BudgetGuard(Decimal(1))
    attempts = 3 if status in RETRY_STATUSES else 1
    client(Scripted([*UNSUPPORTED, *[status] * attempts])).complete(guarded_request(guard))
    assert guard.spent_usd == 0


def test_unparseable_success_stays_fenced() -> None:
    guard = BudgetGuard(Decimal(1))
    request = guarded_request(guard)
    worst = call_worst_case(request)
    response = client(Scripted([*UNSUPPORTED, 200])).complete(request)
    assert response.outcome == "provider_error"
    assert guard.spent_usd == worst


@pytest.mark.parametrize(("error", "fenced"), [("ReadTimeout", True), ("ConnectError", False)])
def test_replayed_transport_failure_follows_the_same_fence(error: str, fenced: bool) -> None:
    guard = BudgetGuard(Decimal(1))
    request = guarded_request(guard)
    worst = call_worst_case(request)

    class ReplayedFailure(httpx.BaseTransport):
        def __init__(self) -> None:
            self.script = Scripted(UNSUPPORTED)

        def handle_request(self, request: httpx.Request) -> httpx.Response:
            if self.script.steps:
                return self.script.handle_request(request)
            raise ReplayedTransportError(error, 3, request)

    response = client(ReplayedFailure()).complete(request)
    assert response.outcome == "provider_error"
    assert guard.spent_usd == (worst if fenced else 0)


def test_probe_failure_is_cached_for_the_client() -> None:
    script = Scripted([503, 503, 503])
    adapter = client(script)
    assert adapter.complete(make_request()).outcome == "provider_error"
    assert adapter.complete(make_request()).outcome == "provider_error"
    assert len(script.requests) == 3


def test_probe_uses_repeat_index_zero_and_relative_endpoint() -> None:
    script = Scripted([*UNSUPPORTED, 400])
    client(script).complete(make_request(repeat_index=2))
    metas = [request.extensions["dee"] for request in script.requests]
    assert [meta["repeat_index"] for meta in metas] == [0, 0, 2]
    assert all(request.url.path == "/v1/chat/completions" for request in script.requests)


# --- Repair bound (pure) -------------------------------------------------------------------------


def test_exactly_one_repair() -> None:
    assert after_validation_failure("call") == "repair"
    assert after_validation_failure("repair") == "schema_invalid"


def test_repair_request_carries_truncated_errors() -> None:
    with pytest.raises(ValidationError) as caught:
        Answer.model_validate_json('{"ok": "maybe", "extra": ' + '"x"' * 1 + "}")
    errors = validation_errors(caught.value)
    assert len(errors) <= REPAIR_ERRORS_LIMIT
    assert "ok" in errors
    original = ({"role": "user", "content": "task"},)
    messages = repair_messages(original, "{bad", "e" * 5000)
    assert messages[0] == original[0]
    assert messages[1] == {"role": "assistant", "content": "{bad"}
    assert messages[2]["role"] == "user"
    assert messages[2]["content"].count("e") >= REPAIR_ERRORS_LIMIT
    assert "e" * (REPAIR_ERRORS_LIMIT + 1) not in messages[2]["content"]


# --- Cassettes -----------------------------------------------------------------------------------


def _record(steps: list[object], tmp_path: Path) -> tuple[Path, Scripted]:
    script = Scripted(steps)  # type: ignore[arg-type]
    cassette = Cassette()
    recording = RecordingTransport(
        script,
        cassette,
        PRICING,
        clock=lambda: 0.0,
        now=lambda: datetime(2026, 11, 28, tzinfo=UTC),
    )
    client(recording).complete(make_request())
    path = tmp_path / "fixture.jsonl.gz"
    cassette.save(path)
    return path, script


def test_recording_keeps_only_terminal_responses(tmp_path: Path) -> None:
    path, script = _record([*UNSUPPORTED, 503, 503, 503], tmp_path)
    records = list(Cassette.load(path))
    assert len(script.requests) == 5
    assert sorted(r.attempt for r in records) == [1, 1, 3]
    terminal = next(r for r in records if r.attempt == 3)
    assert terminal.response == {"status_code": 503, "body": None, "error": None}
    assert terminal.key == cassette_key(terminal.request["body"], 0)  # type: ignore[arg-type]
    assert terminal.request["endpoint"] == "/chat/completions"


def test_recording_keeps_the_last_transient_transport_failure(tmp_path: Path) -> None:
    path, _ = _record(
        [*UNSUPPORTED, httpx.ReadTimeout, httpx.ReadTimeout, httpx.ReadTimeout], tmp_path
    )
    terminal = next(r for r in Cassette.load(path) if r.attempt == 3)
    assert terminal.response["error"] == "ReadTimeout"


def test_recording_persists_each_new_record_before_a_crash(tmp_path: Path) -> None:
    path = tmp_path / "live.jsonl.gz"
    cassette = Cassette()
    recording = RecordingTransport(
        Scripted([*UNSUPPORTED, 503, 503, 503]), cassette, PRICING, persist_to=path
    )
    live = client(recording)
    live.complete(make_request())
    with pytest.raises(AssertionError, match="script ran out"):  # the process dies mid-call
        live.complete(make_request(repeat_index=1))
    saved = Cassette.load(path)
    assert sorted(r.attempt for r in saved) == [1, 1, 3]
    assert saved.dumps() == cassette.dumps()


@pytest.mark.parametrize("status", [401, 403])
def test_recording_never_stores_an_auth_failure(status: int, tmp_path: Path) -> None:
    cassette = Cassette()
    recording = RecordingTransport(Scripted([*UNSUPPORTED, status]), cassette, PRICING)
    with pytest.raises(ProviderAuthError):
        client(recording).complete(make_request())
    assert [r.response["status_code"] for r in cassette] == [400, 400]  # the probe only


def test_cassette_never_stores_url_headers_or_credentials(tmp_path: Path) -> None:
    path, _ = _record([*UNSUPPORTED, 400], tmp_path)
    text = gzip.decompress(path.read_bytes()).decode("utf-8")
    assert SECRET not in text
    assert "provider.example" not in text
    assert "authorization" not in text.lower()


def test_cassette_bytes_are_stable(tmp_path: Path) -> None:
    path, _ = _record([*UNSUPPORTED, 503, 400], tmp_path)
    data = path.read_bytes()
    assert data[4:8] == b"\x00\x00\x00\x00"  # gzip mtime = 0
    records = list(Cassette.load(path))
    assert Cassette(reversed(records)).dumps() == data
    assert Cassette.load(path).dumps() == data


def test_replay_serves_terminal_responses_without_retrying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, _ = _record([*UNSUPPORTED, 503, 503, 503], tmp_path)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", Sentinel().handle_request)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    sleeps = Sleeps()
    replay = ReplayTransport(path)
    response = client(replay, sleeps=sleeps, base_url=None, api_key=None).complete(make_request())
    assert response.outcome == "provider_error"
    assert response.calls[-1].attempts == 3
    assert sleeps.calls == []


def test_replay_reraises_a_recorded_transport_failure(tmp_path: Path) -> None:
    path, _ = _record(
        [*UNSUPPORTED, httpx.ReadTimeout, httpx.ReadTimeout, httpx.ReadTimeout], tmp_path
    )
    response = client(ReplayTransport(path), base_url=None).complete(make_request())
    assert response.outcome == "provider_error"
    assert response.calls[-1].attempts == 3


def test_replay_miss_is_typed_and_never_reaches_the_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", Sentinel().handle_request)
    replay = ReplayTransport(tmp_path / "absent.jsonl.gz")
    with pytest.raises(CassetteMissError, match=r"replay\.cassette_miss"):
        client(replay, base_url=None).complete(make_request())


def test_replay_of_another_repeat_index_misses(tmp_path: Path) -> None:
    path, _ = _record([*UNSUPPORTED, 400], tmp_path)
    with pytest.raises(CassetteMissError):
        client(ReplayTransport(path)).complete(make_request(repeat_index=1))


def test_cassette_rejects_a_record_whose_key_does_not_match(tmp_path: Path) -> None:
    path, _ = _record([*UNSUPPORTED, 400], tmp_path)
    record = next(iter(Cassette.load(path)))
    tampered = record.model_copy(update={"repeat_index": 9})
    with pytest.raises(ValueError, match="key does not match"):
        Cassette([tampered])


def test_request_body_is_canonical_json() -> None:
    script = Scripted([*UNSUPPORTED, 400])
    client(script).complete(make_request())
    for request in script.requests:
        assert request.content == canonical_json(json.loads(request.content))
