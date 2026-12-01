"""The ``dee`` CLI end to end, offline (SPEC §7.2).

``dee ingest`` exits 2 with the error code on an `IngestionError`; ``dee
extract`` accepts the ablation flags and replays the dev cassette; ``dee
verify`` exits 1 when any emitted claim fails; ``dee serve`` never logs the key.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from doc_extract_eval.cli import main
from doc_extract_eval.domain.models import DocumentIR, ExtractionRun
from doc_extract_eval.telemetry import LOGGER
from evals.runner.pricing import PRICING, load_pricing
from tests.git_support import ROOT
from tests.service_support import API_KEY, CASSETTE, MODEL, dev_package

pytestmark = pytest.mark.usefixtures("no_network")
ENV = (
    "PROVIDER_MODE",
    "CASSETTE_PATH",
    "RUNS_DIR",
    "LLM_BASE_URL",
    "LLM_API_KEY",
    "LLM_MODEL",
    "LLM_REASONING_EFFORT",
    "LLM_MAX_OUTPUT_TOKENS",
    "LLM_INPUT_COST_PER_1M",
    "LLM_CACHED_INPUT_COST_PER_1M",
    "LLM_OUTPUT_COST_PER_1M",
    "MAX_USD_PER_RUN",
    "INGESTION_MAX_CELLS",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "OTEL_TRACES_EXPORTER",
    "LOG_LEVEL",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in ENV:
        monkeypatch.delenv(name, raising=False)
    yield
    logging.getLogger(LOGGER).handlers.clear()


@pytest.fixture
def files(tmp_path: Path) -> list[str]:
    paths = []
    for name, data in dev_package().items():
        path = tmp_path / "package" / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
        paths.append(str(path))
    return paths


@pytest.fixture
def replay_env(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = load_pricing(ROOT / PRICING, MODEL)
    pricing = entry.pricing
    monkeypatch.setenv("CASSETTE_PATH", str(CASSETTE))
    monkeypatch.setenv("LLM_MODEL", MODEL)
    monkeypatch.setenv("LLM_REASONING_EFFORT", entry.reasoning_effort or "")
    monkeypatch.setenv("LLM_INPUT_COST_PER_1M", str(pricing.input_per_1m))
    monkeypatch.setenv("LLM_CACHED_INPUT_COST_PER_1M", str(pricing.cached_input_per_1m))
    monkeypatch.setenv("LLM_OUTPUT_COST_PER_1M", str(pricing.output_per_1m))
    monkeypatch.setenv("LLM_API_KEY", API_KEY)


def test_ingest_prints_a_summary_or_the_full_ir(
    files: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["ingest", *files]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["package_id"].startswith("pkg_")
    assert summary["workbook"] == "quote.xlsx"
    assert len(summary["texts"]) == 2
    assert main(["ingest", *files, "--json"]) == 0
    ir = DocumentIR.model_validate_json(capsys.readouterr().out)
    assert ir.semantic_sha256 == summary["semantic_sha256"]


def test_ingest_exits_2_with_the_error_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "quote.xlsx"
    bad.write_bytes(b"plain text, not a workbook")
    assert main(["ingest", str(bad)]) == 2
    err = capsys.readouterr().err
    assert "dee ingest: ingestion.not_zip:" in err
    assert "docs/runbook.md" in err


def test_ingest_streams_without_reading_oversized_workbook_into_ram(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from doc_extract_eval.ingestion import IngestionLimits

    big = tmp_path / "huge.xlsx"
    with big.open("wb") as handle:
        handle.truncate(IngestionLimits().max_workbook_bytes + 4096)

    def _forbid_read_bytes(self: Path) -> bytes:
        raise AssertionError(f"CLI must stream {self}, not call read_bytes()")

    monkeypatch.setattr(Path, "read_bytes", _forbid_read_bytes)
    assert main(["ingest", str(big)]) == 2
    err = capsys.readouterr().err
    assert "ingestion.limit.documents" in err


def test_ingest_enforces_200k_default_and_ingestion_max_cells_env(
    files: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from doc_extract_eval.api.settings import DEFAULT_SERVICE_MAX_CELLS
    from doc_extract_eval.cli.main import _cli_limits

    assert _cli_limits().max_cells == DEFAULT_SERVICE_MAX_CELLS == 200_000

    monkeypatch.setenv("INGESTION_MAX_CELLS", "5")
    assert main(["ingest", *files]) == 2
    err = capsys.readouterr().err
    assert "ingestion.limit.cells" in err

    monkeypatch.setenv("INGESTION_MAX_CELLS", "0")
    assert main(["ingest", *files]) == 2
    err = capsys.readouterr().err
    assert "config.invalid" in err


def test_extract_deterministic_records_the_ablation_flags(
    files: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "run.json"
    argv = ["extract", *files, "--arm", "deterministic", "--framing", "none"]
    argv += ["--hidden-rendering", "inline", "--budget-usd", "0.1", "--out", str(out)]
    assert main(argv) == 0
    run = ExtractionRun.model_validate_json(out.read_bytes())
    assert (run.config.framing, run.config.hidden_rendering) == ("none", "inline")
    assert run.config.budget_usd == Decimal("0.1")
    assert run.result.line_items
    assert run.run_id in capsys.readouterr().err


@pytest.mark.usefixtures("replay_env")
def test_extract_replays_the_dev_cassette_and_ablations_change_the_requests(
    files: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "run.json"
    assert main(["extract", *files, "--provider-mode", "replay", "--out", str(out)]) == 0
    run = ExtractionRun.model_validate_json(out.read_bytes())
    assert run.config.arm == "llm_only_verified"
    assert run.cost.total_usd > 0
    capsys.readouterr()
    # Unframed prompts were never recorded, so replay misses instead of reaching the network.
    argv = ["extract", *files, "--provider-mode", "replay", "--framing", "none"]
    assert main([*argv, "--hidden", "quarantined"]) == 2
    captured = capsys.readouterr()
    assert "replay.cassette_miss" in captured.err
    for text in (captured.out, captured.err, out.read_text()):
        assert API_KEY not in text


def test_extract_refuses_an_llm_arm_without_a_provider(
    files: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["extract", *files, "--arm", "hybrid"]) == 2
    assert "arm.unavailable_in_provider_mode" in capsys.readouterr().err


def test_cli_provider_mode_and_cassette_flags_override_env(
    files: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Even with PROVIDER_MODE=replay in env and no LLM_MODEL, --provider-mode deterministic works.
    monkeypatch.setenv("PROVIDER_MODE", "replay")
    out_det = tmp_path / "det.json"
    assert (
        main(
            [
                "extract",
                *files,
                "--arm",
                "deterministic",
                "--provider-mode",
                "deterministic",
                "--out",
                str(out_det),
            ]
        )
        == 0
    ), capsys.readouterr().err
    assert ExtractionRun.model_validate_json(out_det.read_bytes()).config.arm == "deterministic"

    # When PROVIDER_MODE=replay is in env without CASSETTE_PATH, --cassette flag supplies it.
    entry = load_pricing(ROOT / PRICING, MODEL)
    monkeypatch.setenv("LLM_MODEL", MODEL)
    monkeypatch.setenv("LLM_REASONING_EFFORT", entry.reasoning_effort or "")
    monkeypatch.setenv("LLM_INPUT_COST_PER_1M", str(entry.pricing.input_per_1m))
    monkeypatch.setenv("LLM_CACHED_INPUT_COST_PER_1M", str(entry.pricing.cached_input_per_1m))
    monkeypatch.setenv("LLM_OUTPUT_COST_PER_1M", str(entry.pricing.output_per_1m))
    monkeypatch.delenv("CASSETTE_PATH", raising=False)
    out_rep = tmp_path / "rep.json"
    assert main(["extract", *files, "--cassette", str(CASSETTE), "--out", str(out_rep)]) == 0, (
        capsys.readouterr().err
    )
    assert ExtractionRun.model_validate_json(out_rep.read_bytes()).config.provider_mode == "replay"


@pytest.mark.usefixtures("replay_env")
def test_replay_without_prices_or_with_a_missing_cassette_is_a_config_error(
    files: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv = ["extract", *files, "--provider-mode", "replay"]
    assert main([*argv, "--cassette", str(tmp_path / "missing.gz")]) == 2
    assert "config.invalid" in capsys.readouterr().err
    monkeypatch.delenv("LLM_INPUT_COST_PER_1M")
    assert main(argv) == 2
    assert "config.invalid" in capsys.readouterr().err


def _tampered(run: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Swap one LLM-sourced unit of measure, which no other field derives from."""
    for item in run["result"]["line_items"]:
        field = item["uom"]
        if field["source"] == "llm" and field["value"] is not None:
            field["value"] = "KG" if field["value"] != "KG" else "M"
            return run, f"{item['item_id']}: uom"
    raise AssertionError("no LLM unit of measure to tamper with")


@pytest.mark.usefixtures("replay_env")
def test_verify_exits_0_on_a_clean_run_and_1_when_a_claim_fails(
    files: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "run.json"
    argv = ["extract", *files, "--arm", "hybrid", "--provider-mode", "replay", "--out", str(out)]
    assert main(argv) == 0
    assert main(["verify", str(out), *files]) == 0
    assert ", 0 failed" in capsys.readouterr().out

    tampered, where = _tampered(json.loads(out.read_bytes()))
    bad = tmp_path / "tampered.json"
    bad.write_text(json.dumps(tampered), encoding="utf-8")
    assert main(["verify", str(bad), *files]) == 1
    report = capsys.readouterr().out
    assert f"verify: FAILED {where} failed citation verification" in report
    assert ", 1 failed" in report


def test_verify_refuses_files_from_another_package(
    files: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "run.json"
    assert main(["extract", *files, "--arm", "deterministic", "--out", str(out)]) == 0
    workbook = next(f for f in files if f.endswith(".xlsx"))
    assert main(["verify", str(out), workbook]) == 2
    assert "verify.package_mismatch" in capsys.readouterr().err


@pytest.mark.usefixtures("replay_env")
def test_serve_logs_its_config_with_the_key_redacted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    served: dict[str, Any] = {}

    def run(app: object, **options: Any) -> None:
        served.update(options, app=app)

    monkeypatch.setattr("uvicorn.run", run)
    monkeypatch.setenv("PROVIDER_MODE", "replay")
    monkeypatch.setenv("RUNS_DIR", str(tmp_path / "runs"))
    assert main(["serve", "--host", "0.0.0.0", "--port", "8123"]) == 0  # noqa: S104
    assert (served["host"], served["port"]) == ("0.0.0.0", 8123)  # noqa: S104
    captured = capsys.readouterr()
    line = json.loads(captured.err.splitlines()[-1])
    assert line["event"] == "serve.start"
    assert line["config"]["llm_api_key"] == "set"
    assert line["config"]["provider_mode"] == "replay"
    assert API_KEY not in captured.err + captured.out
