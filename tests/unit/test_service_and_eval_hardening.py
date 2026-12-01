"""Targeted regression tests for v2 lock governance, service hardening, and transient failures."""

from __future__ import annotations

import json
from dataclasses import replace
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
from doc_extract_eval.domain.models import run_id_for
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


@pytest.mark.parametrize(
    "name", ["LLM_MAX_OUTPUT_TOKENS", "MAX_CONCURRENT_EXTRACTIONS", "INGESTION_MAX_CELLS"]
)
@pytest.mark.parametrize("value", ["\u00b2", "1\u00b2", "\u0663"])  # superscript 2, Arabic-Indic 3
def test_settings_reject_non_ascii_digits_as_config_errors(name: str, value: str) -> None:
    with pytest.raises(ConfigError, match=name):
        Settings.from_env({name: value})


def test_run_id_covers_wire_level_llm_knobs(tmp_path: Path) -> None:
    """Changing an LLM wire knob must not return a cached run made with the old value."""
    base = live_settings(tmp_path)
    variants = [
        base,
        replace(base, llm_max_output_tokens=base.llm_max_output_tokens + 1),
        replace(base, llm_reasoning_effort="high"),
        replace(base, llm_reasoning_format="openrouter"),
        replace(base, llm_provider_model="vendor/other-route"),
    ]
    package_sha = "0" * 64
    provider = TracerProvider()
    configs = [
        ExtractionService(settings, tracer=tracer_of(provider)).config(Options(arm="llm_only"))
        for settings in variants
    ]
    assert len({run_id_for(package_sha, config) for config in configs}) == len(variants)
    deterministic = ExtractionService(base, tracer=tracer_of(provider)).config(
        Options(arm="deterministic")
    )
    assert deterministic.llm_request_sha is None
    provider.shutdown()

    # Unset, the field stays out of the canonical form, so evaluation run_ids are unchanged.
    config = configs[0]
    legacy = config.model_copy(update={"llm_request_sha": None})
    assert "llm_request_sha" not in legacy.model_dump(mode="json")
    assert "llm_request_sha" in config.model_dump(mode="json")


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


def test_hidden_columns_finding_is_preserved_in_extraction_result(tmp_path: Path) -> None:
    """`hidden_columns` findings from ingestion must propagate into `result.hidden_content`."""
    import io
    import zipfile

    from doc_extract_eval.cli.main import main as cli_main

    ct_ns = "http://schemas.openxmlformats.org/package/2006/content-types"
    rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    od_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    wb_ct = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
    ws_ct = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"
    rels_ct = "application/vnd.openxmlformats-package.relationships+xml"

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "[Content_Types].xml",
            f'<?xml version="1.0"?><Types xmlns="{ct_ns}">'
            f'<Default Extension="rels" ContentType="{rels_ct}"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{wb_ct}"/>'
            f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{ws_ct}"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            f'<?xml version="1.0"?><Relationships xmlns="{rel_ns}">'
            f'<Relationship Id="rId1" Type="{od_ns}/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            f'xmlns:r="{od_ns}">'
            '<sheets><sheet name="Quote" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<?xml version="1.0"?><Relationships xmlns="{rel_ns}">'
            f'<Relationship Id="rId1" Type="{od_ns}/worksheet" Target="worksheets/sheet1.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<cols><col min="2" max="2" width="0" customWidth="1" hidden="1"/></cols>'
            '<sheetData><row r="1">'
            '<c r="A1" t="inlineStr"><is><t>SKU</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>HiddenSecret</t></is></c>'
            "</row></sheetData></worksheet>",
        )
    provider = TracerProvider()
    service = ExtractionService(Settings(runs_dir=tmp_path / "runs"), tracer=tracer_of(provider))
    run, _ = service.extract(
        [InputFile("hidden_col.xlsx", buf.getvalue())], Options(arm="deterministic")
    )
    provider.shutdown()
    assert any(f.kind == "hidden_columns" for f in run.result.hidden_content)

    # Also verify `dee verify` exits cleanly with code 2 on corrupt JSON.
    bad = tmp_path / "bad.json"
    bad.write_text("{not-valid-json", encoding="utf-8")
    xlsx = tmp_path / "hidden_col.xlsx"
    xlsx.write_bytes(buf.getvalue())
    assert cli_main(["verify", str(bad), str(xlsx)]) == 2
