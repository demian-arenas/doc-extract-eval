"""Targeted regression tests for v2 lock governance, service hardening, and transient failures."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider

from doc_extract_eval.api.app import create_app
from doc_extract_eval.api.service import (
    ExtractionService,
    Options,
    RequestInvalidError,
    check_uploads,
)
from doc_extract_eval.api.settings import DEFAULT_SERVICE_MAX_CELLS, ConfigError, Settings
from doc_extract_eval.ingestion.limits import InputFile
from doc_extract_eval.store import RunStore
from doc_extract_eval.telemetry import tracer_of
from evals.runner import lock
from evals.runner.run import RunSpec
from tests.service_support import dev_package, live_settings

ROOT = Path(__file__).resolve().parents[2]


def test_v2_lock_check_passes_on_repo_and_detects_jev_drift(tmp_path: Path) -> None:
    assert lock.check_v2_lock(ROOT) == []
    for rel in (lock.V2_LOCK, lock.V2_MANIFEST, lock.V2_JEV):
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((ROOT / rel).read_bytes())
    (tmp_path / lock.V2_JEV).write_text("# tampered\n", encoding="utf-8")
    problems = lock.check_v2_lock(tmp_path)
    assert any("jev.py" in p for p in problems)


def test_v2_lock_check_fails_closed_when_lock_deleted_with_v2_artifacts(tmp_path: Path) -> None:
    manifest = tmp_path / lock.V2_MANIFEST
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_bytes((ROOT / lock.V2_MANIFEST).read_bytes())
    problems = lock.check_v2_lock(tmp_path)
    assert any("missing" in p for p in problems)


def test_v2_run_spec_is_sealed() -> None:
    spec = RunSpec(split="test_v2", arms=("llm_only",), model="gpt-6-luna")
    assert spec.sealed is True


def test_extensionless_txt_or_md_is_not_classified_as_text_addendum() -> None:
    files = [InputFile("quote.xlsx", b""), InputFile("txt", b"hello")]
    with pytest.raises(RequestInvalidError, match="got 2 workbooks"):
        check_uploads(files)


def test_settings_wires_reasoning_format_provider_model_and_max_cells() -> None:
    default = Settings.from_env({})
    assert default.limits.max_cells == DEFAULT_SERVICE_MAX_CELLS

    s = Settings.from_env(
        {
            "PROVIDER_MODE": "deterministic",
            "LLM_REASONING_FORMAT": "openrouter",
            "LLM_PROVIDER_MODEL": "qwen/qwen3.8-flash",
            "INGESTION_MAX_CELLS": "150000",
        }
    )
    assert s.llm_reasoning_format == "openrouter"
    assert s.llm_provider_model == "qwen/qwen3.8-flash"
    assert s.limits.max_cells == 150_000
    assert s.summary()["llm_reasoning_format"] == "openrouter"

    with pytest.raises(ConfigError, match="LLM_REASONING_FORMAT"):
        Settings.from_env({"LLM_REASONING_FORMAT": "bogus"})
    with pytest.raises(ConfigError, match="INGESTION_MAX_CELLS"):
        Settings.from_env({"INGESTION_MAX_CELLS": "0"})


def test_transient_provider_failure_is_not_permanently_cached(tmp_path: Path) -> None:
    """A 503 outage returns a partial run without poisoning RunStore on retry."""
    calls = 0
    fail_now = True

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if fail_now:
            return httpx.Response(503, json={"error": {"message": "upstream unavailable"}})
        req = json.loads(request.content)
        rf = req.get("response_format", {})
        schema = rf.get("json_schema", {}).get("schema", {})
        props = schema.get("properties", {})
        if "ok" in props:
            payload: dict[str, object] = {"ok": True}
        else:
            payload = {k: ([] if v.get("type") == "array" else None) for k, v in props.items()}
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-recover",
                "model": "gpt-6-luna",
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(payload)}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    store = RunStore(tmp_path / "runs")
    provider = TracerProvider()
    service = ExtractionService(
        live_settings(tmp_path),
        tracer=tracer_of(provider),
        store=store,
        transport=httpx.MockTransport(handler),
    )
    pkg_files = [InputFile(name, data) for name, data in dev_package().items()]

    run1, created1 = service.extract(pkg_files, Options(arm="llm_only"))
    assert created1 is True
    assert run1.status == "partial"
    assert store.find(run1.run_id) is None
    calls_after_outage = calls
    assert calls_after_outage >= 1

    fail_now = False
    run2, created2 = service.extract(pkg_files, Options(arm="llm_only"))
    assert created2 is True
    assert run2.run_id == run1.run_id
    assert run2.status == "succeeded"
    assert calls > calls_after_outage
    assert store.find(run2.run_id) is not None

    # Subsequent identical request now reuses the succeeded run from RunStore.
    calls_after_recovery = calls
    run3, created3 = service.extract(pkg_files, Options(arm="llm_only"))
    assert created3 is False
    assert run3.run_id == run2.run_id
    assert calls == calls_after_recovery
    service.close()
    provider.shutdown()


@pytest.mark.anyio
async def test_api_accepts_uppercase_multipart_content_type(tmp_path: Path) -> None:
    app = create_app(Settings(runs_dir=tmp_path / "runs"))
    pkg = dev_package()
    boundary = "----deeTestBoundary"
    parts: list[bytes] = []
    for name, data in pkg.items():
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="files"; filename="{name}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n".encode()
            + data
            + b"\r\n"
        )
    parts.append(
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="arm"\r\n\r\n'
        f"deterministic\r\n--{boundary}--\r\n".encode()
    )
    body = b"".join(parts)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/extractions",
            content=body,
            headers={"Content-Type": f"MULTIPART/FORM-DATA; boundary={boundary}"},
        )
    assert response.status_code == 201
