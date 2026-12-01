"""PII and secret regex scan (SPEC §9, AC #24).

Every positive vector is assembled at runtime, so this file never holds a
literal string the scan would flag.
"""

from __future__ import annotations

import gzip
import json
import re
from pathlib import Path

import pytest

from evals.runner.git import git
from tests.git_support import ISOLATED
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


# --- Git history (--git-history) -----------------------------------------------------------


def history_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "--quiet", "--initial-branch=main")
    return root


def commit_all(root: Path, message: str) -> None:
    git(root, "add", "--all")
    git(root, *ISOLATED, "commit", "--quiet", "--allow-empty", "-m", message)


EMPTY_DENYLIST = '{"format": 1, "salt": "00", "entries": [], "exemptions": []}\n'


def test_git_history_finds_a_secret_deleted_from_the_working_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = history_repo(tmp_path)
    (root / "notes.txt").write_text(f"first\n{POSITIVES['openai_key']}\n", encoding="utf-8")
    cassette = root / "calls.jsonl.gz"
    cassette.write_bytes(gzip.compress(f"{POSITIVES['email']}\n".encode(), mtime=0))
    commit_all(root, "leak")
    (root / "notes.txt").write_text("first\nclean\n", encoding="utf-8")
    cassette.unlink()
    commit_all(root, "scrub")

    assert scan_secrets.main(["--root", str(root)]) == 0  # the working tree is clean
    capsys.readouterr()
    assert scan_secrets.main(["--root", str(root), "--git-history"]) == 1
    out = capsys.readouterr().out
    assert re.search(r"^notes\.txt@[0-9a-f]{12}:2: openai_key$", out, re.MULTILINE)
    assert re.search(r"^calls\.jsonl\.gz@[0-9a-f]{12}:1: email$", out, re.MULTILINE)
    assert "sk-" not in out  # the matched text is never echoed


def test_git_history_requires_committed_denylists_to_stay_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = history_repo(tmp_path)
    for relative in scan_secrets.COMMITTED_DENYLISTS:
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(EMPTY_DENYLIST, encoding="utf-8")
    commit_all(root, "empty denylists")
    assert scan_secrets.main(["--root", str(root), "--git-history"]) == 0
    assert "committed denylists empty" in capsys.readouterr().out

    leaked = json.loads(EMPTY_DENYLIST) | {"entries": [{"category": "x", "sha256": "ab" * 32}]}
    denylist = root / scan_secrets.COMMITTED_DENYLISTS[0]
    denylist.write_text(json.dumps(leaked), encoding="utf-8")
    commit_all(root, "add an entry")
    denylist.write_text(EMPTY_DENYLIST, encoding="utf-8")
    commit_all(root, "remove it again")

    assert scan_secrets.main(["--root", str(root), "--git-history"]) == 1
    out = capsys.readouterr().out
    pattern = (
        rf"^{re.escape(scan_secrets.COMMITTED_DENYLISTS[0])}@[0-9a-f]{{12}}: committed entries$"
    )
    assert re.search(pattern, out, re.MULTILINE)
    assert scan_secrets.COMMITTED_DENYLISTS[1] not in out


def test_git_history_takes_no_paths(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        scan_secrets.main(["--root", str(tmp_path), "--git-history", "x.txt"])
