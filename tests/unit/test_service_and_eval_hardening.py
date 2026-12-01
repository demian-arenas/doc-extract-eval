"""Targeted regression tests for v2 lock governance, service config, and extension handling."""

from __future__ import annotations

from pathlib import Path

import pytest

from doc_extract_eval.api.service import RequestInvalidError, check_uploads
from doc_extract_eval.api.settings import ConfigError, Settings
from doc_extract_eval.ingestion.limits import InputFile
from evals.runner import lock

ROOT = Path(__file__).resolve().parents[2]


def test_v2_lock_check_passes_on_repo_and_detects_jev_drift(tmp_path: Path) -> None:
    assert lock.check_v2_lock(ROOT) == []
    # Copy v2 lock + manifest + tampered jev.py into tmp_path
    for rel in (lock.V2_LOCK, lock.V2_MANIFEST, lock.V2_JEV):
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((ROOT / rel).read_bytes())
    (tmp_path / lock.V2_JEV).write_text("# tampered\n", encoding="utf-8")
    problems = lock.check_v2_lock(tmp_path)
    assert any("jev.py" in p for p in problems)


def test_extensionless_txt_or_md_is_not_classified_as_text_addendum() -> None:
    # A file literally named "txt" (no dot) must be treated as a workbook, not text/plain.
    files = [InputFile("quote.xlsx", b""), InputFile("txt", b"hello")]
    with pytest.raises(RequestInvalidError, match="got 2 workbooks"):
        check_uploads(files)


def test_settings_wires_reasoning_format_and_provider_model() -> None:
    s = Settings.from_env(
        {
            "PROVIDER_MODE": "deterministic",
            "LLM_REASONING_FORMAT": "openrouter",
            "LLM_PROVIDER_MODEL": "qwen/qwen3.8-flash",
        }
    )
    assert s.llm_reasoning_format == "openrouter"
    assert s.llm_provider_model == "qwen/qwen3.8-flash"
    assert s.summary()["llm_reasoning_format"] == "openrouter"

    with pytest.raises(ConfigError, match="LLM_REASONING_FORMAT"):
        Settings.from_env({"LLM_REASONING_FORMAT": "bogus"})
