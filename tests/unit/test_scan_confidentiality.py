"""Salted-hash confidentiality scanner (SPEC §9, AC #24)."""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from pathlib import Path

import pytest

from tools import scan_confidentiality as scan

# A made-up phrase that no committed denylist holds; it exists only in this test.
TERM = "zorblax quantum"
SALT = "00" * 16


def write_denylist(path: Path, terms: dict[str, str], exemptions: list[dict[str, str]]) -> Path:
    entries = [
        {"category": category, "sha256": scan.ngram_hash(SALT, scan.normalize_term(term))}
        for term, category in terms.items()
    ]
    path.write_text(
        json.dumps({"format": 1, "salt": SALT, "entries": entries, "exemptions": exemptions}),
        encoding="utf-8",
    )
    return path


def run_cli(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, denylist: Path, *files: Path
) -> tuple[int, str]:
    argv = ["--denylist", str(denylist), "--root", str(tmp_path), *map(str, files)]
    code = scan.main(argv)
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def assert_term_not_echoed(output: str) -> None:
    lowered = output.casefold()
    for token in TERM.split():
        assert token not in lowered


def test_reports_path_line_and_category_without_the_term(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    denylist = write_denylist(tmp_path / "deny.json", {TERM: "test_category"}, [])
    doc = tmp_path / "notes.md"
    # Fullwidth letters and mixed case normalize to the same n-gram under NFKC-casefold.
    fullwidth = "".join(chr(ord(char) + 0xFEE0) for char in "ZORBLAX")
    doc.write_text(f"first line\nsee {fullwidth}-Quantum here\n", encoding="utf-8")

    code, output = run_cli(capsys, tmp_path, denylist, doc)

    assert code == 1
    assert "notes.md:2: category test_category" in output
    assert_term_not_echoed(output)


def test_detects_a_phrase_wrapped_across_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    denylist = write_denylist(tmp_path / "deny.json", {TERM: "test_category"}, [])
    doc = tmp_path / "wrapped.txt"
    doc.write_text("intro text zorblax\nquantum continues\n", encoding="utf-8")

    code, output = run_cli(capsys, tmp_path, denylist, doc)

    assert code == 1
    assert "wrapped.txt:1: category test_category" in output


def test_token_boundaries_prevent_substring_hits(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    denylist = write_denylist(tmp_path / "deny.json", {"zorblax": "test_category"}, [])
    doc = tmp_path / "clean.txt"
    doc.write_text("zorblaxian and prezorblax are different tokens\n", encoding="utf-8")

    code, _ = run_cli(capsys, tmp_path, denylist, doc)

    assert code == 0


def test_local_denylist_adds_owner_specific_terms(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    denylist = write_denylist(tmp_path / "deny.json", {}, [])
    local = tmp_path / "local-denylist.txt"
    local.write_text("# owner-specific names, never committed\nZorblax Quantum\n", encoding="utf-8")
    monkeypatch.setenv("DEE_LOCAL_DENYLIST", str(local))
    doc = tmp_path / "doc.txt"
    doc.write_text("a zorblax quantum mention\n", encoding="utf-8")

    code, output = run_cli(capsys, tmp_path, denylist, doc)

    assert code == 1
    assert "doc.txt:1: category local" in output
    assert_term_not_echoed(output)


def test_missing_local_denylist_fails_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    denylist = write_denylist(tmp_path / "deny.json", {}, [])
    monkeypatch.setenv("DEE_LOCAL_DENYLIST", str(tmp_path / "absent.txt"))
    doc = tmp_path / "doc.txt"
    doc.write_text("harmless\n", encoding="utf-8")

    code, output = run_cli(capsys, tmp_path, denylist, doc)

    assert code == 2
    assert "DEE_LOCAL_DENYLIST" in output


def test_local_terms_longer_than_three_tokens_are_rejected_without_echo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    denylist = write_denylist(tmp_path / "deny.json", {}, [])
    local = tmp_path / "local.txt"
    local.write_text("zorblax quantum flux capacitor\n", encoding="utf-8")
    monkeypatch.setenv("DEE_LOCAL_DENYLIST", str(local))
    doc = tmp_path / "doc.txt"
    doc.write_text("harmless\n", encoding="utf-8")

    code, output = run_cli(capsys, tmp_path, denylist, doc)

    assert code == 2
    assert "local.txt:1" in output
    assert_term_not_echoed(output)


def test_exemption_is_pinned_to_the_exact_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rule_line = "Never mention zorblax quantum in fixtures."
    exemption = {
        "path": "rules.md",
        "line_sha256": hashlib.sha256(rule_line.encode("utf-8")).hexdigest(),
        "reason": "the rule that names the forbidden category",
    }
    denylist = write_denylist(tmp_path / "deny.json", {TERM: "test_category"}, [exemption])
    rules = tmp_path / "rules.md"
    rules.write_text(f"# Rules\n{rule_line}\n", encoding="utf-8")

    assert run_cli(capsys, tmp_path, denylist, rules)[0] == 0

    rules.write_text(f"# Rules\n{rule_line}\nAlso zorblax quantum here.\n", encoding="utf-8")
    code, output = run_cli(capsys, tmp_path, denylist, rules)
    assert code == 1
    assert "rules.md:3: category test_category" in output
    assert "rules.md:2" not in output


def test_stale_exemption_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    exemption = {"path": "rules.md", "line_sha256": "ab" * 32, "reason": "line was reworded"}
    denylist = write_denylist(tmp_path / "deny.json", {TERM: "test_category"}, [exemption])
    rules = tmp_path / "rules.md"
    rules.write_text("nothing forbidden here\n", encoding="utf-8")

    code, output = run_cli(capsys, tmp_path, denylist, rules)

    assert code == 1
    assert "stale exemption" in output
    assert "rules.md" in output


def test_add_command_stores_only_salted_hashes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    denylist = write_denylist(tmp_path / "deny.json", {}, [])
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(f"{TERM}\n"))

    assert scan.main(["add", "--denylist", str(denylist), "--category", "test_category"]) == 0
    stored = denylist.read_text(encoding="utf-8")
    assert_term_not_echoed(stored + capsys.readouterr().out)

    doc = tmp_path / "doc.txt"
    doc.write_text("zorblax quantum\n", encoding="utf-8")
    assert run_cli(capsys, tmp_path, denylist, doc)[0] == 1


@pytest.mark.parametrize(
    "path", [scan.DEFAULT_DENYLIST, scan.REPO_ROOT / "evals" / "external" / "screen_denylist.json"]
)
def test_committed_denylists_hold_a_salt_and_no_entries(path: Path) -> None:
    # Salted hashes of short terms are dictionary-guessable, so sensitive terms live only
    # in the local DEE_LOCAL_DENYLIST file; the committed files carry the salt alone.
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"format", "salt", "entries", "exemptions"}
    assert re.fullmatch(r"[0-9a-f]{64}", data["salt"])
    assert data["entries"] == []
    for exemption in data["exemptions"]:
        assert set(exemption) == {"path", "line_sha256", "reason"}
        assert re.fullmatch(r"[0-9a-f]{64}", exemption["line_sha256"])


def test_repository_files_have_zero_hits(capsys: pytest.CaptureFixture[str]) -> None:
    assert scan.main([]) == 0, capsys.readouterr().out


def test_decompressed_cassettes_are_scanned(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    denylist = write_denylist(tmp_path / "deny.json", {TERM: "test_category"}, [])
    cassette = tmp_path / "dev__model.jsonl.gz"
    cassette.write_bytes(gzip.compress(b'{"a": 1}\n{"content": "Zorblax quantum"}\n', mtime=0))

    code, output = run_cli(capsys, tmp_path, denylist, cassette)

    assert code == 1
    assert "dev__model.jsonl.gz:2: category test_category" in output
    assert_term_not_echoed(output)
