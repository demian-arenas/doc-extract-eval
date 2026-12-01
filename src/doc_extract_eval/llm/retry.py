"""Pure retry classification, backoff, and `Retry-After` handling (SPEC §5.5).

`classify` is the single decision table shared by the adapter's attempt loop
and the recording transport, so both agree on which attempt is terminal.
"""

from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum

import httpx

MAX_ATTEMPTS = 3
BACKOFF_BASE_S = 1.0
BACKOFF_FACTOR = 2.0
BACKOFF_CAP_S = 20.0
RETRY_AFTER_CAP_S = 60.0
CONNECT_TIMEOUT_S = 10.0
READ_TIMEOUT_S = 120.0

RETRY_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
AUTH_STATUSES = frozenset({401, 403})
# Connect and read timeouts, plus a connection reset (surfaced by httpx as a read
# or write error, or as a server disconnect before any response).
RETRY_ERRORS: tuple[type[httpx.TransportError], ...] = (
    httpx.ConnectTimeout,
    httpx.ReadTimeout,
    httpx.ReadError,
    httpx.WriteError,
    httpx.RemoteProtocolError,
)

# Failures raised before any request byte can reach the provider, so nothing can be billed.
UNSENT_ERRORS: tuple[type[httpx.TransportError], ...] = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.UnsupportedProtocol,
)
_UNSENT_ERROR_NAMES = frozenset(error.__name__ for error in UNSENT_ERRORS)


class Disposition(StrEnum):
    SUCCESS = "success"
    RETRY = "retry"  # transient: retry while attempts remain
    FAIL = "fail"  # never retried: the call's units abstain PROVIDER_ERROR
    AUTH_ABORT = "auth_abort"  # 401/403: the whole run aborts


def classify(outcome: int | type[BaseException]) -> Disposition:
    """Classify an HTTP status code or a transport exception type."""
    if isinstance(outcome, int):
        if 200 <= outcome < 300:
            return Disposition.SUCCESS
        if outcome in AUTH_STATUSES:
            return Disposition.AUTH_ABORT
        if outcome in RETRY_STATUSES:
            return Disposition.RETRY
        return Disposition.FAIL
    if issubclass(outcome, RETRY_ERRORS):
        return Disposition.RETRY
    return Disposition.FAIL


def may_be_billed(outcome: int | type[BaseException] | str) -> bool:
    """Whether an attempt without reported usage may still have been billed upstream.

    Fails closed: a success without usage, a 5xx (the gateway may have forwarded the
    request), and any transport failure after the connection opened (timeouts, resets,
    or a recorded error by name) all may be billed. Only a 4xx rejection or a failure
    before transmission is known to be free.
    """
    if isinstance(outcome, int):
        return 200 <= outcome < 300 or outcome >= 500
    if isinstance(outcome, str):
        return outcome not in _UNSENT_ERROR_NAMES
    return not issubclass(outcome, UNSENT_ERRORS)


def is_terminal(disposition: Disposition, attempt: int) -> bool:
    """Whether attempt number ``attempt`` (1-based) ends the call."""
    return disposition is not Disposition.RETRY or attempt >= MAX_ATTEMPTS


def backoff_delay(attempt: int, rand: float, retry_after: float | None = None) -> float:
    """Seconds to wait after failed attempt ``attempt`` (1-based).

    Full jitter over ``min(cap, base · factor^(attempt-1))``; a `Retry-After`
    value wins when present and is honored up to 60 s.
    """
    if attempt < 1 or not 0.0 <= rand <= 1.0:
        raise ValueError("attempt is 1-based and rand lies in [0, 1]")
    if retry_after is not None:
        return min(max(retry_after, 0.0), RETRY_AFTER_CAP_S)
    ceiling = min(BACKOFF_CAP_S, BACKOFF_BASE_S * BACKOFF_FACTOR ** (attempt - 1))
    return rand * ceiling


def parse_retry_after(value: str | None, now: datetime | None = None) -> float | None:
    """Parse a `Retry-After` header (delta-seconds or HTTP-date); None if absent or invalid."""
    if value is None:
        return None
    text = value.strip()
    if text.isdigit():
        return float(int(text))
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max((when - (now or datetime.now(UTC))).total_seconds(), 0.0)
