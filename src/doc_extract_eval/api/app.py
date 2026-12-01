"""The FastAPI app (SPEC §7.1): three endpoints and ``application/problem+json`` errors.

``POST /v1/extractions`` counts request bytes as they stream in and stops at
``max_upload_bytes``, before any multipart parsing or ingestion. The extraction
itself runs synchronously in a threadpool. No request field selects the
provider mode or an ablation knob.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from decimal import Decimal, InvalidOperation
from typing import Any, Final

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from opentelemetry.sdk.trace import TracerProvider
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import Message, Receive

from doc_extract_eval import __version__
from doc_extract_eval.ingestion import IngestionError, InputFile
from doc_extract_eval.llm.cassette import CassetteMissError
from doc_extract_eval.llm.client import ProviderAuthError
from doc_extract_eval.store import RunNotFoundError, RunStore
from doc_extract_eval.telemetry import LOGGER, build_tracer_provider, error_code, tracer_of

from .service import (
    DEFAULT_ARM,
    ArmUnavailableError,
    ExtractionService,
    Options,
    RequestInvalidError,
    RequestTimeoutError,
    RequestTooLargeError,
    is_transient_partial,
)
from .settings import ARMS, Settings

PROBLEM: Final = "application/problem+json"
FIELDS: Final = frozenset({"files", "arm", "budget_usd"})
MAX_FILES: Final = 64  # more than 21 files reach ingestion's own document limit first
MAX_FIELDS: Final = 8
log = logging.getLogger(f"{LOGGER}.api")
TITLES: Final = {
    400: "Bad Request",
    404: "Not Found",
    408: "Request Timeout",
    413: "Content Too Large",
    415: "Unsupported Media Type",
    422: "Unprocessable Content",
    500: "Internal Server Error",
    502: "Bad Gateway",
}


def problem(status: int, code: str, detail: str, **extra: Any) -> JSONResponse:
    body = {
        "type": f"urn:doc-extract-eval:problem:{code}",
        "title": TITLES.get(status, "Error"),
        "status": status,
        "detail": detail,
        "code": code,
        **extra,
    }
    return JSONResponse(body, status_code=status, media_type=PROBLEM)


def _capped(receive: Receive, limit: int) -> Receive:
    """A ``receive`` that raises once more than ``limit`` body bytes have streamed in."""
    seen = 0

    async def counted() -> Message:
        nonlocal seen
        message = await receive()
        if message["type"] == "http.request":
            seen += len(message.get("body", b""))
            if seen > limit:
                raise RequestTooLargeError(limit)
        return message

    return counted


async def _form(request: Request, limit: int) -> FormData:
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > limit:
        raise RequestTooLargeError(limit)
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        raise RequestInvalidError("send multipart/form-data with a files field")
    capped = Request(request.scope, _capped(request.receive, limit))
    return await capped.form(max_files=MAX_FILES, max_fields=MAX_FIELDS)


def _single(form: FormData, name: str) -> str | None:
    values = form.getlist(name)
    if not values:
        return None
    if len(values) > 1 or not isinstance(values[0], str):
        raise RequestInvalidError(f"{name} is a single text field")
    return values[0]


def _parse(form: FormData) -> tuple[list[InputFile], Options]:
    unknown = sorted(set(form.keys()) - FIELDS)
    if unknown:
        shown = ", ".join(name[:40] for name in unknown[:5])
        raise RequestInvalidError(f"unknown form fields: {shown}; allowed: {', '.join(FIELDS)}")
    files = []
    for upload in form.getlist("files"):
        if not isinstance(upload, UploadFile) or not upload.filename:
            raise RequestInvalidError("each files part must be a named file upload")
        files.append(InputFile(upload.filename, upload.file))
    arm = _single(form, "arm") or DEFAULT_ARM
    if arm not in ARMS:
        raise RequestInvalidError(f"arm must be one of {', '.join(ARMS)}")
    budget_text = _single(form, "budget_usd")
    budget = None
    if budget_text is not None:
        try:
            budget = Decimal(budget_text)
        except InvalidOperation:
            raise RequestInvalidError("budget_usd must be a decimal amount") from None
    return files, Options(arm=arm, budget_usd=budget)


Handler = Callable[[Request, Exception], Awaitable[Response]]
_CODED = (
    RequestInvalidError,
    RequestTimeoutError,
    RequestTooLargeError,
    ArmUnavailableError,
    RunNotFoundError,
)


def _handlers() -> dict[type[Exception], Handler]:
    async def coded(request: Request, error: Exception) -> Response:
        if not isinstance(error, _CODED):
            raise TypeError(f"unexpected coded error: {type(error).__name__}")
        detail = str(error).removeprefix(f"{error.code}: ")
        return problem(error.http_status, error.code, detail)

    async def ingestion(request: Request, error: Exception) -> Response:
        if not isinstance(error, IngestionError):
            raise TypeError(f"unexpected ingestion error: {type(error).__name__}")
        return problem(error.http_status, error.code, error.message, context=error.detail)

    async def cassette_miss(request: Request, error: Exception) -> Response:
        if not isinstance(error, CassetteMissError):
            raise TypeError(f"unexpected cassette error: {type(error).__name__}")
        return problem(
            422,
            error.code,
            "the replay cassette has no recording of a request this run needs; "
            "replay never reaches the network",
        )

    async def auth(request: Request, error: Exception) -> Response:
        if not isinstance(error, ProviderAuthError):
            raise TypeError(f"unexpected auth error: {type(error).__name__}")
        return problem(502, error.code, f"the provider answered HTTP {error.status_code}")

    async def http(request: Request, error: Exception) -> Response:
        if not isinstance(error, StarletteHTTPException):
            raise TypeError(f"unexpected HTTP error: {type(error).__name__}")
        if error.status_code == 400:
            return problem(400, RequestInvalidError.code, str(error.detail))
        if error.status_code == 404:
            return problem(404, "route.not_found", "no such route")
        return problem(error.status_code, f"http.{error.status_code}", str(error.detail))

    async def internal(request: Request, error: Exception) -> Response:
        # The message may quote document content, so only the error type is logged or returned.
        log.error("unhandled error", extra={"event": "request.failed", "code": error_code(error)})
        return problem(500, "internal.error", "the server failed; the logs carry the error type")

    return {
        **dict.fromkeys(_CODED, coded),
        IngestionError: ingestion,
        CassetteMissError: cassette_miss,
        ProviderAuthError: auth,
        StarletteHTTPException: http,
        Exception: internal,
    }


def create_app(
    settings: Settings,
    *,
    tracer_provider: TracerProvider | None = None,
    transport: httpx.BaseTransport | None = None,
) -> FastAPI:
    """The service app. ``tracer_provider`` and ``transport`` are injection points for tests."""
    owned = tracer_provider is None
    provider = tracer_provider or build_tracer_provider(
        service_name=settings.otel_service_name,
        otlp_endpoint=settings.otel_exporter_otlp_endpoint,
        traces_exporter=settings.otel_traces_exporter,
    )
    store = RunStore(settings.runs_dir)
    service = ExtractionService(
        settings, tracer=tracer_of(provider), store=store, transport=transport
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        service.close()
        if owned:
            provider.shutdown()

    app = FastAPI(
        title="doc-extract-eval",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    for error, handler in _handlers().items():
        app.add_exception_handler(error, handler)

    upload_semaphore = asyncio.Semaphore(max(settings.max_concurrent_extractions * 4, 16))
    extraction_semaphore = asyncio.Semaphore(settings.max_concurrent_extractions)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "provider_mode": settings.provider_mode}

    @app.post("/v1/extractions")
    async def create_extraction(request: Request) -> Response:
        # Hold upload_semaphore through form.close() so concurrent buffered uploads (up to
        # max_upload_bytes each) stay bounded when extraction_semaphore is saturated, while
        # upload_read_timeout_s keeps slowloris clients from holding read slots indefinitely.
        async with upload_semaphore:
            try:
                async with asyncio.timeout(settings.upload_read_timeout_s):
                    form = await _form(request, settings.limits.max_upload_bytes)
            except TimeoutError:
                raise RequestTimeoutError(settings.upload_read_timeout_s) from None
            try:
                files, options = _parse(form)
                async with extraction_semaphore:
                    run, created = await run_in_threadpool(
                        service.extract, files, options, span_name="POST /v1/extractions"
                    )
            finally:
                await form.close()
        transient = is_transient_partial(run)
        headers = {} if transient else {"Location": f"/v1/extractions/{run.run_id}"}
        return Response(
            run.model_dump_json(),
            status_code=201 if (created and not transient) else 200,
            headers=headers,
            media_type="application/json",
        )

    @app.get("/v1/extractions/{run_id:path}")
    async def get_extraction(run_id: str) -> Response:
        run = await run_in_threadpool(store.get, run_id)
        return Response(run.model_dump_json(), media_type="application/json")

    return app
