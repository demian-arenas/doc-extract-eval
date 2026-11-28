"""PII and secret regex scan (SPEC §9, AC #24).

Every positive vector is assembled at runtime, so this file never holds a
literal string the scan would flag.
"""

from __future__ import annotations

import gzip
from pathlib import Path

import pytest

from tools import scan_secrets

POSITIVES = {
    "email": "contact " + "jordan.lee" + "@" + "example.org" + " today",
    "us_phone": "call (" + "212" + ") 555-" + "0142",
    "us_phone_dashed": "call " + "-".join(["212", "555", "0142"]),
    "ssn": "id " + "-".join(["123", "45", "6789"]),
    "ein": "ein " + "12" + "-" + "3456789",
    "openai_key": "key " + "sk" + "-" + "proj" + "Ab3dE" * 6,
    "google_api_key": "AI" + "za" + "Sy" + "x" * 33,
    "github_token": "gh" + "p_" + "aB1" * 12,
    "private_key": "-----BEGIN " + "OPENSSH " + "PRIVATE KEY-----",
    "llm_api_key": "LLM_API_KEY" + "=" + "abc123",
    "llm_api_key_quoted": "export LLM_API_KEY" + '="' + 'abc123"',
    "scratch_path": "see " + "/" + "tmp" + "/run.log",
    "internal_path": "see " + "." + "factory" + "/docs/x.md",
    "home_path": "at " + "/" + "Users" + "/alex/project",
}

PATTERN_OF = {
    "us_phone_dashed": "us_phone",
    "llm_api_key_quoted": "llm_api_key",
}

NEGATIVES = [
    "LLM_API_KEY=",
    'LLM_API_KEY=""',
    "LLM_API_KEY=  # set locally",
    "LLM_API_KEY=\nLLM_MODEL=some-model",
    "a non-empty `LLM_API_KEY=` in tracked files",
    "Date 2026-11-27 and version 1.0.0",
    "keys look like `sk-…`, `AIza…`, `ghp_…`",
    "sha256 7129342f39426712f82a9e534ad19ca5b70ed3b89d721cd49a3f12d2e7e34b64",
    "pin astral-sh/setup-uv@v6.4.3 and .tmp/ scratch",
    "-----BEGIN CERTIFICATE-----",
]


@pytest.mark.parametrize("name", sorted(POSITIVES))
def test_flags_each_pattern_without_echoing_the_match(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    doc = tmp_path / "doc.txt"
    doc.write_text(f"clean first line\n{POSITIVES[name]}\n", encoding="utf-8")

    code = scan_secrets.main(["--root", str(tmp_path), str(doc)])
    output = capsys.readouterr().out

    assert code == 1
    assert f"doc.txt:2: {PATTERN_OF.get(name, name)}" in output
    secret_part = POSITIVES[name].split()[-1]
    assert secret_part not in output


@pytest.mark.parametrize("text", NEGATIVES)
def test_ignores_lookalikes(text: str) -> None:
    assert scan_secrets.scan_text(text) == []


def test_every_spec_pattern_is_covered() -> None:
    required = {
        "email",
        "us_phone",
        "ssn",
        "ein",
        "openai_key",
        "google_api_key",
        "github_token",
        "private_key",
        "llm_api_key",
    }
    assert required <= set(scan_secrets.PATTERNS)
    assert required <= {PATTERN_OF.get(name, name) for name in POSITIVES}


def test_repository_files_have_zero_hits(capsys: pytest.CaptureFixture[str]) -> None:
    assert scan_secrets.main([]) == 0, capsys.readouterr().out


def test_gzip_files_are_scanned_decompressed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cassette = tmp_path / "calls.jsonl.gz"
    lines = f'{{"clean": 1}}\n{{"text": "{POSITIVES["email"]}"}}\n'
    cassette.write_bytes(gzip.compress(lines.encode("utf-8"), mtime=0))

    assert scan_secrets.main(["--root", str(tmp_path), str(cassette)]) == 1
    assert "calls.jsonl.gz:2: email" in capsys.readouterr().out
