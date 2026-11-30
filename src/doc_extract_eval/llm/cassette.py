"""Record/replay cassettes as injected `httpx` transports (ADR-002 §3, SPEC §5.5).

A cassette is gzip JSONL (gzip ``mtime=0``) of `CassetteRecord`s sorted by key.
The key is ``cassette_key(body, repeat_index)`` over the relative endpoint
``/chat/completions``, so it never depends on the base URL, headers, or
credentials, and a clean clone replays with ``LLM_BASE_URL`` unset. Recording
keeps only the terminal response of each call, with its attempt count; replay
serves that response once and never falls through to the network.
"""

from __future__ import annotations

import gzip
import json
import os
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, cast

import httpx
from pydantic import JsonValue

from doc_extract_eval.domain.models import CASSETTE_ENDPOINT, CassetteRecord, cassette_key

from .budget import Pricing, cost_usd
from .retry import Disposition, classify, is_terminal
from .usage import USAGE_MAPPERS, ZERO_USAGE

EXTENSION: Final = "dee"  # request extension: {"repeat_index": int, "attempt": int}
ATTEMPTS_EXTENSION: Final = "dee_attempts"  # response extension set by replay
LATENCY_EXTENSION: Final = "dee_latency_ms"  # recorded provider latency, set by replay
SCHEMA_VERSION: Final = 1


class CassetteMissError(LookupError):
    """Replay found no record for a request; replay never falls through to the network."""

    code = "replay.cassette_miss"

    def __init__(self, key: str) -> None:
        super().__init__(f"{self.code}: no cassette record for key {key}")
        self.key = key


class ReplayedTransportError(httpx.TransportError):
    """A recorded terminal transport failure, re-raised by replay without retrying."""

    def __init__(self, error: str, attempts: int, request: httpx.Request) -> None:
        super().__init__(f"recorded transport failure: {error}", request=request)
        self.error = error
        self.attempts = attempts


def request_meta(request: httpx.Request) -> tuple[dict[str, JsonValue], int, int]:
    """The JSON body, repeat index, and attempt number of an adapter request."""
    body, repeat_index, attempt, _ = request_meta_with_endpoint(request)
    return body, repeat_index, attempt


def request_meta_with_endpoint(
    request: httpx.Request,
) -> tuple[dict[str, JsonValue], int, int, str]:
    """The JSON body, repeat index, attempt number, and relative endpoint of a request."""
    meta = request.extensions.get(EXTENSION)
    if not isinstance(meta, Mapping):
        raise ValueError("cassette transports need the adapter's request extension")
    body = json.loads(request.content)
    if not isinstance(body, dict):
        raise ValueError("a cassette request body is a JSON object")
    endpoint = meta.get("endpoint")
    resolved_endpoint = endpoint if isinstance(endpoint, str) and endpoint else CASSETTE_ENDPOINT
    return body, int(meta["repeat_index"]), int(meta["attempt"]), resolved_endpoint


def _json_body(content: bytes) -> JsonValue:
    try:
        return cast(JsonValue, json.loads(content))
    except ValueError:
        return None


class Cassette:
    """An in-memory set of records, at most one per key (the first one recorded wins)."""

    def __init__(self, records: Iterable[CassetteRecord] = ()) -> None:
        self._lock = threading.RLock()
        self._records: dict[str, CassetteRecord] = {}
        for record in records:
            self.add(record)

    @classmethod
    def load(cls, path: Path) -> Cassette:
        """Load a cassette file; a missing file is an empty cassette."""
        if not path.exists():
            return cls()
        lines = gzip.decompress(path.read_bytes()).decode("utf-8").splitlines()
        return cls(CassetteRecord.model_validate_json(line) for line in lines if line)

    def add(self, record: CassetteRecord) -> bool:
        body = record.request.get("body")
        raw_endpoint = record.request.get("endpoint")
        endpoint = (
            raw_endpoint if isinstance(raw_endpoint, str) and raw_endpoint else CASSETTE_ENDPOINT
        )
        if not isinstance(body, dict) or record.key != cassette_key(
            body, record.repeat_index, endpoint=endpoint
        ):
            raise ValueError("cassette record key does not match its request body")
        with self._lock:
            if record.key in self._records:
                return False
            self._records[record.key] = record
            return True

    def get(self, key: str) -> CassetteRecord | None:
        with self._lock:
            return self._records.get(key)

    def __len__(self) -> int:
        with self._lock:
            return len(self._records)

    def __iter__(self) -> Iterator[CassetteRecord]:
        with self._lock:
            ordered = [self._records[key] for key in sorted(self._records)]
        return iter(ordered)

    def dumps(self) -> bytes:
        lines = [
            json.dumps(
                record.model_dump(mode="json"),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            )
            for record in self
        ]
        payload = "".join(line + "\n" for line in lines).encode("utf-8")
        return gzip.compress(payload, compresslevel=9, mtime=0)

    def save(self, path: Path) -> None:
        with self._lock:
            data = self.dumps()
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                os.chmod(tmp, 0o644)
                Path(tmp).replace(path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise


class ReplayTransport(httpx.BaseTransport):
    """Serve recorded terminal responses by key; a miss raises `CassetteMissError`."""

    def __init__(self, cassette: Cassette | Path) -> None:
        self._source = cassette
        self._cassette: Cassette | None = cassette if isinstance(cassette, Cassette) else None

    @property
    def cassette(self) -> Cassette:
        if self._cassette is None:
            assert isinstance(self._source, Path)
            self._cassette = Cassette.load(self._source)
        return self._cassette

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body, repeat_index, _, endpoint = request_meta_with_endpoint(request)
        key = cassette_key(body, repeat_index, endpoint=endpoint)
        record = self.cassette.get(key)
        if record is None:
            raise CassetteMissError(key)
        response = record.response
        error = response.get("error")
        if isinstance(error, str):
            raise ReplayedTransportError(error, record.attempt, request)
        status = response.get("status_code")
        if not isinstance(status, int):
            raise ValueError(f"cassette record {key} has no status code")
        raw = response.get("body")
        content = b"" if raw is None else json.dumps(raw, ensure_ascii=False).encode("utf-8")
        return httpx.Response(
            status,
            content=content,
            headers={"content-type": "application/json"},
            request=request,
            extensions={ATTEMPTS_EXTENSION: record.attempt, LATENCY_EXTENSION: record.latency_ms},
        )


class RecordingTransport(httpx.BaseTransport):
    """Forward to a live transport and record each call's terminal response.

    Auth failures are not recorded: they depend on the credential, which never
    enters a cassette, so replaying one would abort a run that holds no key.
    With ``persist_to``, the cassette is saved atomically after every new record,
    so an interrupted live run keeps every response it already paid for.
    """

    def __init__(
        self,
        inner: httpx.BaseTransport,
        cassette: Cassette,
        pricing: Pricing,
        *,
        usage_dialect: str = "openai",
        persist_to: Path | None = None,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.inner = inner
        self.cassette = cassette
        self.pricing = pricing
        self.persist_to = persist_to
        self._usage = USAGE_MAPPERS[usage_dialect]
        self._clock = clock
        self._now = now

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body, repeat_index, attempt, endpoint = request_meta_with_endpoint(request)
        started = self._clock()
        try:
            response = self.inner.handle_request(request)
            response.read()
        except httpx.TransportError as exc:
            if is_terminal(classify(type(exc)), attempt):
                outcome: dict[str, JsonValue] = {
                    "status_code": None,
                    "body": None,
                    "error": type(exc).__name__,
                }
                self._record(body, repeat_index, attempt, outcome, started, endpoint=endpoint)
            raise
        disposition = classify(response.status_code)
        # A 401/403 describes the credential, not the request: never content-address it.
        if disposition is not Disposition.AUTH_ABORT and is_terminal(disposition, attempt):
            outcome = {
                "status_code": response.status_code,
                "body": _json_body(response.content),
                "error": None,
            }
            self._record(body, repeat_index, attempt, outcome, started, endpoint=endpoint)
        return response

    def _record(
        self,
        body: dict[str, JsonValue],
        repeat_index: int,
        attempt: int,
        outcome: dict[str, JsonValue],
        started: float,
        *,
        endpoint: str = CASSETTE_ENDPOINT,
    ) -> None:
        latency_ms = max(int((self._clock() - started) * 1000), 0)
        raw = outcome["body"]
        usage = (self._usage(raw) if isinstance(raw, dict) else None) or ZERO_USAGE
        model = raw.get("model") if isinstance(raw, dict) else None
        record: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "key": cassette_key(body, repeat_index, endpoint=endpoint),
            "request": {"endpoint": endpoint, "body": body},
            "response": outcome,
            "model_returned": model if isinstance(model, str) else None,
            "usage": usage,
            "cost_usd": cost_usd(usage, self.pricing),
            "pricing_sha": self.pricing.sha,
            "latency_ms": latency_ms,
            "attempt": attempt,
            "repeat_index": repeat_index,
            "recorded_at": self._now(),
        }
        if self.cassette.add(CassetteRecord.model_validate(record)) and self.persist_to:
            self.cassette.save(self.persist_to)
