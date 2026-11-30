"""The HTTP API through `httpx.ASGITransport`, offline (SPEC §7.1; AC #15).

Every endpoint, the idempotent repeat (including reordered uploads), and every
§7.1 / §3 problem code, in ``deterministic`` and ``replay`` modes. The only
injected transport is the live-mode 401 at the provider boundary.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
from collections.abc import AsyncIterator, Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from doc_extract_eval import __version__
from doc_extract_eval.api.app import create_app
from doc_extract_eval.api.service import ExtractionService
from doc_extract_eval.api.settings import Settings
from doc_extract_eval.domain.models import ExtractionRun
from doc_extract_eval.ingestion import IngestionLimits
from doc_extract_eval.ingestion.limits import MIB
from doc_extract_eval.telemetry import configure_logging
from evals.synth.hostile import CASES, HostileCase
from tests.service_support import (
    API_KEY,
    XLSX_CT,
    call,
    deterministic_settings,
    dev_package,
    empty_cassette,
    live_settings,
    replay_settings,
    uploads,
    without_member,
)

pytestmark = pytest.mark.usefixtures("no_network")
PACKAGE = dev_package()
WORKBOOK = next(name for name in PACKAGE if name.endswith(".xlsx"))
MODES = ("deterministic", "replay")


def settings_for(mode: str, tmp_path: Path, **changes: Any) -> Settings:
    runs = tmp_path / "runs"
    if mode == "replay":
        return replay_settings(runs, **changes)
    return deterministic_settings(runs, **changes)


def arm_for(mode: str) -> dict[str, str]:
    """Deterministic mode runs only the rules; replay runs the default `llm_only_verified`."""
    return {"arm": "deterministic"} if mode == "deterministic" else {}


def post(app: FastAPI, files: dict[str, bytes], **data: str) -> httpx.Response:
    return call(app, "POST", "/v1/extractions", files=uploads(files), data=data)


def assert_problem(response: httpx.Response, status: int, code: str) -> dict[str, object]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, object] = response.json()
    assert body["code"] == code
    assert body["status"] == status
    assert {"type", "title", "detail"} <= set(body)
    return body


# --- Endpoints ----------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_healthz_reports_version_and_server_mode(mode: str, tmp_path: Path) -> None:
    response = call(create_app(settings_for(mode, tmp_path)), "GET", "/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__, "provider_mode": mode}


@pytest.mark.parametrize("mode", MODES)
def test_create_returns_201_then_200_for_a_reordered_identical_upload(
    mode: str, tmp_path: Path
) -> None:
    app = create_app(settings_for(mode, tmp_path))
    created = post(app, PACKAGE, **arm_for(mode))
    assert created.status_code == 201, created.text
    run = ExtractionRun.model_validate_json(created.content)
    assert created.headers["location"] == f"/v1/extractions/{run.run_id}"
    assert run.run_id.startswith("run_")
    assert run.cost.stages[0].stage == "ingest"
    assert run.cost.total_usd == sum((s.usd for s in run.cost.stages), Decimal(0))
    assert run.cost.budget_usd == Decimal("0.25")
    if mode == "replay":
        assert run.config.arm == "llm_only_verified"
        assert run.cost.total_usd > 0
        assert run.cost.latency_source == "recorded"
        assert run.models_returned
    else:
        assert run.cost.total_usd == 0
    assert run.result.line_items

    reordered = dict(reversed(list(PACKAGE.items())))
    repeat = post(app, reordered, **arm_for(mode))
    assert repeat.status_code == 200
    assert ExtractionRun.model_validate_json(repeat.content) == run

    fetched = call(app, "GET", f"/v1/extractions/{run.run_id}")
    assert fetched.status_code == 200
    assert ExtractionRun.model_validate_json(fetched.content) == run
    stored = sorted(p.name for p in (tmp_path / "runs").iterdir())
    assert stored == [f"{run.run_id}.json"]


def test_run_identity_covers_arm_and_budget(tmp_path: Path) -> None:
    app = create_app(replay_settings(tmp_path / "runs"))
    ids = {
        post(app, PACKAGE, **data).json()["run_id"]
        for data in ({"arm": "deterministic"}, {"arm": "hybrid"}, {"budget_usd": "0.2"}, {})
    }
    assert len(ids) == 4


def test_the_deterministic_run_id_does_not_depend_on_the_server_mode(tmp_path: Path) -> None:
    det = post(create_app(deterministic_settings(tmp_path / "a")), PACKAGE, arm="deterministic")
    rep = post(create_app(replay_settings(tmp_path / "b")), PACKAGE, arm="deterministic")
    assert det.json()["run_id"] == rep.json()["run_id"]


@pytest.mark.parametrize(
    "run_id",
    ["run_" + "0" * 32, "run_xyz", "..%2F..%2Fetc%2Fpasswd", "a/b/c", "run_" + "0" * 32 + ".json"],
)
def test_unknown_or_malformed_run_ids_are_404_run_not_found(run_id: str, tmp_path: Path) -> None:
    app = create_app(deterministic_settings(tmp_path / "runs"))
    assert_problem(call(app, "GET", f"/v1/extractions/{run_id}"), 404, "run.not_found")


# --- Request problems ---------------------------------------------------------------------------


def _bad_requests() -> dict[str, Callable[[FastAPI], httpx.Response]]:
    texts = {n: d for n, d in PACKAGE.items() if not n.endswith(".xlsx")}
    return {
        "no files": lambda app: post(app, {}, arm="deterministic"),
        "addenda only": lambda app: post(app, texts, arm="deterministic"),
        "two workbooks": lambda app: post(
            app, {**PACKAGE, "second.xlsx": PACKAGE[WORKBOOK]}, arm="deterministic"
        ),
        "client provider mode": lambda app: post(app, PACKAGE, provider_mode="live"),
        "ablation knob": lambda app: post(app, PACKAGE, arm="deterministic", framing="none"),
        "unknown arm": lambda app: post(app, PACKAGE, arm="router"),
        "budget above cap": lambda app: post(app, PACKAGE, arm="deterministic", budget_usd="0.26"),
        "negative budget": lambda app: post(app, PACKAGE, arm="deterministic", budget_usd="-1"),
        "budget not a number": lambda app: post(app, PACKAGE, budget_usd="lots"),
        "file as text field": lambda app: call(
            app, "POST", "/v1/extractions", data={"files": "x"}, files={"arm": ("a", b"b")}
        ),
        "not multipart": lambda app: call(app, "POST", "/v1/extractions", json={"files": []}),
    }


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("case", sorted(_bad_requests()))
def test_malformed_requests_are_400_request_invalid(mode: str, case: str, tmp_path: Path) -> None:
    app = create_app(settings_for(mode, tmp_path))
    assert_problem(_bad_requests()[case](app), 400, "request.invalid")
    assert not (tmp_path / "runs").exists()


def test_a_declared_body_over_32_mib_is_413_before_reading(tmp_path: Path) -> None:
    app = create_app(deterministic_settings(tmp_path / "runs"))
    response = call(
        app,
        "POST",
        "/v1/extractions",
        content=b"",
        headers={
            "content-type": "multipart/form-data; boundary=b",
            "content-length": str(32 * MIB + 1),
        },
    )
    assert_problem(response, 413, "request.too_large")


HEAD = (
    b'--b\r\nContent-Disposition: form-data; name="arm"\r\n\r\ndeterministic\r\n'
    b'--b\r\nContent-Disposition: form-data; name="files"; filename="q.xlsx"\r\n'
    b"Content-Type: application/octet-stream\r\n\r\n"
)
TAIL = b"\r\n--b--\r\n"


def _streamed(app: FastAPI, total: int) -> tuple[httpx.Response, int]:
    """A chunked multipart upload of ``total`` bytes: one file part of filler bytes."""
    sent = 0

    async def body() -> AsyncIterator[bytes]:
        nonlocal sent
        yield HEAD
        sent = len(HEAD)
        filler = total - len(HEAD) - len(TAIL)
        while filler > 0:
            piece = b"x" * min(MIB, filler)
            filler -= len(piece)
            sent += len(piece)
            yield piece
        sent += len(TAIL)
        yield TAIL

    response = call(
        app,
        "POST",
        "/v1/extractions",
        content=body(),
        headers={"content-type": "multipart/form-data; boundary=b"},
    )
    return response, sent


def test_the_stream_counter_stops_at_32_mib_without_a_content_length(tmp_path: Path) -> None:
    app = create_app(deterministic_settings(tmp_path / "runs"))
    response, sent = _streamed(app, 40 * MIB)
    assert_problem(response, 413, "request.too_large")
    assert sent <= 33 * MIB  # reading stopped at the cap, long before the 40 MiB end
    at_cap, sent = _streamed(app, 32 * MIB)
    assert sent == 32 * MIB
    # Exactly 32 MiB passes the counter and reaches ingestion, which caps a workbook at 25 MiB.
    assert_problem(at_cap, 413, "ingestion.limit.documents")


def _ingestion_inputs() -> list[tuple[str, dict[str, bytes], dict[str, object], int, str]]:
    """(label, files, limits, status, code) for every §3 code not covered by a hostile fixture."""
    texts = {n: d for n, d in PACKAGE.items() if not n.endswith(".xlsx")}
    many = {f"note-{i:02d}.txt": b"Note." for i in range(21)}
    workbook = PACKAGE[WORKBOOK]
    no_types = without_member(workbook, "[Content_Types].xml")
    return [
        ("text decode", {**PACKAGE, "bad.txt": b"\xff\xfe"}, {}, 422, "ingestion.text_decode"),
        ("21 addenda", {WORKBOOK: workbook, **many}, {}, 413, "ingestion.limit.documents"),
        ("workbook bytes", PACKAGE, {"max_workbook_bytes": 100}, 413, "ingestion.limit.documents"),
        ("text bytes", PACKAGE, {"max_text_bytes": 10}, 413, "ingestion.limit.documents"),
        ("sheets", PACKAGE, {"max_sheets": 1}, 413, "ingestion.limit.sheets"),
        ("members", PACKAGE, {"max_zip_members": 3}, 413, "ingestion.limit.members"),
        ("missing part", {WORKBOOK: no_types, **texts}, {}, 422, "ingestion.missing_part"),
    ]


# The 1M-cell default cap takes seconds to reach; the ingestion suite covers it at the default.
# Here a lower cap trips the same check, and the test is about the code-to-problem mapping.
FAST_LIMITS: dict[str, dict[str, object]] = {"cell_count_bomb": {"max_cells": 10_000}}


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
def test_every_hostile_fixture_maps_to_its_problem_code(
    mode: str, case: HostileCase, tmp_path: Path
) -> None:
    overrides = {**case.limits_override, **FAST_LIMITS.get(case.name, {})}
    limits = IngestionLimits(**overrides)  # type: ignore[arg-type]
    app = create_app(settings_for(mode, tmp_path, limits=limits))
    body = assert_problem(
        post(app, {case.filename: case.build()}, **arm_for(mode)),
        case.http_status,
        case.expected_code,
    )
    assert isinstance(body["context"], dict)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("case", _ingestion_inputs(), ids=lambda case: case[0])
def test_every_remaining_ingestion_code_maps_to_its_problem(
    mode: str, case: tuple[str, dict[str, bytes], dict[str, object], int, str], tmp_path: Path
) -> None:
    _, files, limits, status, code = case
    app = create_app(settings_for(mode, tmp_path, limits=IngestionLimits(**limits)))  # type: ignore[arg-type]
    assert_problem(post(app, files, **arm_for(mode)), status, code)


def test_an_llm_arm_in_deterministic_mode_is_422(tmp_path: Path) -> None:
    app = create_app(deterministic_settings(tmp_path / "runs"))
    for data in ({}, {"arm": "llm_only"}, {"arm": "hybrid"}):
        assert_problem(post(app, PACKAGE, **data), 422, "arm.unavailable_in_provider_mode")


def test_a_replay_cassette_miss_is_422_and_stores_nothing(tmp_path: Path) -> None:
    app = create_app(replay_settings(tmp_path / "runs", empty_cassette(tmp_path / "empty.gz")))
    assert_problem(post(app, PACKAGE), 422, "replay.cassette_miss")
    assert not (tmp_path / "runs").exists()


def test_a_provider_auth_failure_is_502_and_never_echoes_the_key(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []

    def unauthorized(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(401, json={"error": {"message": "invalid key"}})

    stream = io.StringIO()
    configure_logging("DEBUG", stream)
    try:
        app = create_app(
            live_settings(tmp_path / "runs"), transport=httpx.MockTransport(unauthorized)
        )
        response = post(app, PACKAGE)
    finally:
        logging.getLogger("doc_extract_eval").handlers.clear()
    assert_problem(response, 502, "provider.auth_failed")
    assert seen
    assert seen[0].headers["authorization"] == f"Bearer {API_KEY}"  # sent to the provider only
    logs = stream.getvalue()
    assert '"code": "provider.auth_failed"' in logs
    for text in (response.text, logs, json.dumps(dict(response.headers))):
        assert API_KEY not in text
    assert not (tmp_path / "runs").exists()


def test_unknown_routes_are_problems(tmp_path: Path) -> None:
    app = create_app(deterministic_settings(tmp_path / "runs"))
    assert_problem(call(app, "GET", "/v2/nothing"), 404, "route.not_found")
    response = call(app, "POST", "/v1/extractions", files=[("files", ("q.xlsx", b"", XLSX_CT))])
    assert_problem(response, 422, "arm.unavailable_in_provider_mode")  # default arm needs an LLM


def test_an_unexpected_failure_is_a_500_problem_without_its_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> object:
        raise RuntimeError("quoted cell text that must not leave the server")

    monkeypatch.setattr(ExtractionService, "extract", broken)
    app = create_app(deterministic_settings(tmp_path / "runs"))

    async def send() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://dee.test") as client:
            return await client.post(
                "/v1/extractions", files=uploads(PACKAGE), data={"arm": "deterministic"}
            )

    response = asyncio.run(send())
    body = assert_problem(response, 500, "internal.error")
    assert "quoted cell text" not in response.text
    assert body["detail"]


def test_settings_max_concurrent_extractions_default_and_validation() -> None:
    from doc_extract_eval.api.settings import ConfigError

    assert Settings.from_env({}).max_concurrent_extractions == 4

    s = Settings.from_env({"MAX_CONCURRENT_EXTRACTIONS": "2"})
    assert s.max_concurrent_extractions == 2
    assert s.summary()["max_concurrent_extractions"] == 2

    for bad in ("0", "-1", "abc"):
        with pytest.raises(ConfigError, match="MAX_CONCURRENT_EXTRACTIONS"):
            Settings.from_env({"MAX_CONCURRENT_EXTRACTIONS": bad})


def test_service_caches_provider_capabilities_across_extractions(tmp_path: Path) -> None:
    probe_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal probe_calls
        payload = json.loads(request.content)
        is_probe = (
            isinstance(payload.get("response_format"), dict)
            and payload["response_format"].get("json_schema", {}).get("name") == "probe"
        )
        if is_probe:
            probe_calls += 1
            return httpx.Response(
                200,
                json={
                    "model": "gpt-6-luna-test",
                    "choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            )
        return httpx.Response(
            200,
            json={
                "model": "gpt-6-luna-test",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": '{"line_items": [], "proposals": []}'},
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            },
        )

    app = create_app(live_settings(tmp_path / "runs"), transport=httpx.MockTransport(handler))
    # Two distinct budgets avoid run-store cache hits so both requests create an LLM client.
    r1 = post(app, PACKAGE, arm="hybrid", budget_usd="0.20")
    r2 = post(app, PACKAGE, arm="hybrid", budget_usd="0.21")
    assert r1.status_code == 201, r1.text
    assert r2.status_code == 201, r2.text
    assert probe_calls == 1


def test_slowloris_uploads_time_out_without_starving_fast_extractions(tmp_path: Path) -> None:
    settings = Settings(
        provider_mode="deterministic",
        runs_dir=tmp_path / "runs",
        max_concurrent_extractions=2,
        upload_read_timeout_s=0.15,
    )
    app = create_app(settings)

    async def run_probe() -> tuple[list[int], int]:
        stalled_started = asyncio.Event()
        stalled_count = 0

        async def stalled_stream() -> AsyncIterator[bytes]:
            nonlocal stalled_count
            yield b'--boundary\r\nContent-Disposition: form-data; name="arm"\r\n\r\n'
            stalled_count += 1
            if stalled_count >= 4:
                stalled_started.set()
            await asyncio.sleep(5)
            yield b"deterministic\r\n--boundary--\r\n"

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://dee.test") as client:
            slow_tasks = [
                asyncio.create_task(
                    client.post(
                        "/v1/extractions",
                        headers={"content-type": "multipart/form-data; boundary=boundary"},
                        content=stalled_stream(),
                    )
                )
                for _ in range(4)
            ]
            await asyncio.wait_for(stalled_started.wait(), timeout=2.0)
            fast = await client.post(
                "/v1/extractions", files=uploads(PACKAGE), data={"arm": "deterministic"}
            )
            slow_responses = await asyncio.gather(*slow_tasks)
            return [r.status_code for r in slow_responses], fast.status_code

    slow_statuses, fast_status = asyncio.run(run_probe())
    assert fast_status == 201
    assert slow_statuses == [408, 408, 408, 408]
