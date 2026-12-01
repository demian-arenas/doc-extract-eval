"""Offline unit and integration tests for the ExtractBench external track (SPEC §6.7, AC #22)."""

from __future__ import annotations

import hashlib
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from doc_extract_eval.domain.canonical import sha256_hex
from evals.cli import main as evals_main
from evals.external.fetch import (
    HashMismatchError,
    ScreenFailureError,
    case_paths,
    fetch_external,
    resolve_file_url,
    screen_fetched_corpus,
)
from evals.external.runner import ExternalRunSpec, run_external
from evals.external.score import score_external_run, smoke_score_expected
from evals.external.select import (
    DEFAULT_MANIFEST,
    PINNED_DATASET_REPO,
    PINNED_DATASET_REVISION,
    PINNED_MANIFEST_SHA256,
    PINNED_SCORER_PACKAGE,
    PINNED_SCORER_REVISION,
    CandidateDocument,
    ExternalDocEntry,
    ExternalManifest,
    has_array_of_objects,
    is_strict_born_digital,
    load_external_denylist,
    load_manifest,
    manifest_sha256,
    select_candidates,
)
from evals.external.select import main as select_main
from evals.runner import lock
from evals.runner.results import SCRATCH, verify_results
from evals.runner.run import LiveProvider
from tests.git_support import ROOT, Repo
from tools.scan_confidentiality import Denylist, ngram_hash

SAMPLE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "issuer": {"type": "string"},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "code": {"type": "string"},
                    "amount": {"type": "number"},
                    "flag": {"type": "boolean"},
                },
                "required": ["code", "amount", "flag"],
            },
        },
    },
    "required": ["issuer", "items"],
}


def _mini_manifest(
    root: Path,
    *,
    expected_output: dict[str, Any] | None = None,
    schema: dict[str, Any] | None = None,
) -> tuple[Path, ExternalManifest, dict[str, bytes]]:
    pdf_bytes = b"%PDF-1.4\nconstructed-clean-bytes\n"
    test_payload = {
        "tags": ["domain:D1", "source:synthetic"],
        "data_schema": schema or SAMPLE_SCHEMA,
        "expected_output": expected_output
        or {
            "issuer": "Northwind Corp",
            "items": [{"code": "A-100", "amount": 42.5, "flag": True}],
        },
        "_field_rules": {},
    }
    test_bytes = json.dumps(test_payload, sort_keys=True).encode("utf-8")
    doc_id = "short/sample_doc"
    entry = ExternalDocEntry(
        id=doc_id,
        split="short",
        domain="D1",
        source="synthetic",
        n_pages=2,
        pdf_path="tasks/short--sample-doc/environment/document.pdf",
        pdf_sha256=sha256_hex(pdf_bytes),
        test_json_path="tasks/short--sample-doc/tests/reference.test.json",
        test_json_sha256=sha256_hex(test_bytes),
    )
    msha = manifest_sha256([doc_id])
    manifest = ExternalManifest(
        schema_version=1,
        manifest_id="mini_clean",
        dataset_repo=PINNED_DATASET_REPO,
        dataset_revision=PINNED_DATASET_REVISION,
        scorer_repo="run-llama/ExtractBench",
        scorer_revision=PINNED_SCORER_REVISION,
        scorer_package=PINNED_SCORER_PACKAGE,
        license="Apache-2.0",
        manifest_sha256=msha,
        n_documents=1,
        documents=(entry,),
    )
    root.mkdir(parents=True, exist_ok=True)
    manifest_path = root / "mini_manifest.json"
    manifest_path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    url_map = {
        resolve_file_url(PINNED_DATASET_REPO, PINNED_DATASET_REVISION, entry.pdf_path): pdf_bytes,
        resolve_file_url(
            PINNED_DATASET_REPO, PINNED_DATASET_REVISION, entry.test_json_path
        ): test_bytes,
    }
    return manifest_path, manifest, url_map


def _fake_pages(_raw: bytes) -> tuple[str, ...]:
    return (
        "Issuer: Northwind Corp.\nSummary of items follows on page two.",
        "Line item code A-100 priced at $42.50 (confirmed active).",
    )


# --- Manifest & selector ------------------------------------------------------------------------


def test_committed_manifest_reproduces_pinned_sha256_and_docs_exist() -> None:
    manifest = load_manifest(ROOT / DEFAULT_MANIFEST, verify_pinned=True)
    assert manifest.manifest_id == "q60_strict_clean"
    assert manifest.n_documents == 60
    assert len(manifest.documents) == 60
    assert manifest.dataset_revision == PINNED_DATASET_REVISION
    assert manifest_sha256(d.id for d in manifest.documents) == PINNED_MANIFEST_SHA256
    assert select_main(["--root", str(ROOT)]) == 0
    assert (ROOT / "evals/external/DATASET.md").is_file()
    assert (ROOT / "THIRD_PARTY_DATA.md").is_file()


def test_selection_funnel_filters_perception_schema_confidentiality_and_pii() -> None:
    salt = "22" * 32  # synthetic test salt
    dl = Denylist(salt=salt, entries={ngram_hash(salt, "blockedtoken"): "cat_a_core_terms"})
    long_page = " ".join(["procurement"] * 25)
    assert is_strict_born_digital(["domain:D1"], [long_page])
    assert not is_strict_born_digital(["perception:P2"], [long_page])
    assert not is_strict_born_digital([], ["short"])
    assert has_array_of_objects(SAMPLE_SCHEMA)
    assert not has_array_of_objects({"type": "object", "properties": {"a": {"type": "string"}}})

    # Construct placeholder PII at runtime so source never contains a literal PII match.
    fake_email = "contact" + "@" + "example.org"
    candidates = [
        CandidateDocument(
            "short/ok", "p/ok.pdf", ["domain:D1"], SAMPLE_SCHEMA, "{}", "{}", [long_page]
        ),
        CandidateDocument(
            "short/scan", "p/scan.pdf", ["perception:P2"], SAMPLE_SCHEMA, "{}", "{}", [long_page]
        ),
        CandidateDocument(
            "short/no_arr",
            "p/no_arr.pdf",
            ["domain:D1"],
            {"type": "object", "properties": {"x": {"type": "string"}}},
            "{}",
            "{}",
            [long_page],
        ),
        CandidateDocument(
            "short/forb",
            "p/forb.pdf",
            ["domain:D1"],
            SAMPLE_SCHEMA,
            "{}",
            "{}",
            [f"{long_page} blockedtoken"],
        ),
        CandidateDocument(
            "short/pii",
            "p/pii.pdf",
            ["domain:D1"],
            SAMPLE_SCHEMA,
            "{}",
            f'{{"note": "{fake_email}"}}',
            [long_page],
        ),
    ]
    result = select_candidates(candidates, dl)
    assert result.total == 5
    assert result.strict_born_digital == 4
    assert result.array_bearing == 3
    assert result.post_confidentiality == 2
    assert result.qualifying_ids == ("short/ok",)
    assert result.manifest_sha256 == hashlib.sha256(b"short/ok").hexdigest()


# --- Fetch, tamper detection, and mechanical screen ---------------------------------------------


def test_fetch_verifies_hashes_caches_and_never_touches_excluded_docs(tmp_path: Path) -> None:
    manifest_path, manifest, url_map = _mini_manifest(tmp_path)
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        body = url_map.get(str(request.url))
        return httpx.Response(200, content=body) if body is not None else httpx.Response(404)

    data_dir = tmp_path / "data"
    transport = httpx.MockTransport(handler)
    first = fetch_external(
        ROOT,
        manifest_path=manifest_path,
        data_dir=data_dir,
        transport=transport,
        verify_pinned=False,
        extract_pages=_fake_pages,
    )
    assert first.downloaded_files == 2
    assert first.cached_files == 0
    assert first.screened_documents == 1
    assert set(requested) == set(url_map)
    assert all(url.startswith("https://") for url in requested)
    assert not any(url.endswith(".jsonl") for url in requested)

    # Second fetch hits cache with zero new HTTP requests.
    requested.clear()
    second = fetch_external(
        ROOT,
        manifest_path=manifest_path,
        data_dir=data_dir,
        transport=transport,
        verify_pinned=False,
        extract_pages=_fake_pages,
    )
    assert second.downloaded_files == 0
    assert second.cached_files == 2
    assert requested == []

    # Tampering a cached file aborts and deletes the tampered file.
    pdf_path, _ = case_paths(data_dir, manifest.documents[0].id)
    pdf_path.write_bytes(b"tampered-bytes")
    with pytest.raises(HashMismatchError):
        fetch_external(
            ROOT,
            manifest_path=manifest_path,
            data_dir=data_dir,
            transport=transport,
            verify_pinned=False,
            extract_pages=_fake_pages,
        )
    assert not pdf_path.exists()


def test_fetch_aborts_and_deletes_on_wrong_remote_hash(tmp_path: Path) -> None:
    manifest_path, manifest, _ = _mini_manifest(tmp_path)
    data_dir = tmp_path / "data"
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, content=b"wrong-content"))
    with pytest.raises(HashMismatchError):
        fetch_external(
            ROOT,
            manifest_path=manifest_path,
            data_dir=data_dir,
            transport=transport,
            verify_pinned=False,
            extract_pages=_fake_pages,
        )
    pdf_path, test_path = case_paths(data_dir, manifest.documents[0].id)
    assert not pdf_path.exists()
    assert not test_path.exists()
    assert list(data_dir.rglob("*.part")) == []


def test_screen_aborts_on_confidentiality_and_pii_hits_without_leaking_term(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Confidentiality hit via DEE_LOCAL_DENYLIST (no forbidden literal in repo)
    blocked_term = "zephyrquartz"
    local_dl = tmp_path / "local_terms.txt"
    local_dl.write_text(f"{blocked_term}\n", encoding="utf-8")
    monkeypatch.setenv("DEE_LOCAL_DENYLIST", str(local_dl))

    manifest_path, manifest, url_map = _mini_manifest(tmp_path)
    data_dir = tmp_path / "data"
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=url_map[str(req.url)]))
    fetch_external(
        ROOT,
        manifest_path=manifest_path,
        data_dir=data_dir,
        transport=transport,
        run_screen=False,
        verify_pinned=False,
    )
    with pytest.raises(ScreenFailureError) as exc_info:
        screen_fetched_corpus(
            manifest,
            data_dir,
            root=ROOT,
            extract_pages=lambda _b: (f"Contains {blocked_term} inside PDF page text.",),
        )
    assert blocked_term not in str(exc_info.value)
    assert exc_info.value.hits[0].source == "pdf_text"
    assert exc_info.value.hits[0].category == "local"

    # 2. PII hit in expected_output (runtime-assembled email)
    monkeypatch.delenv("DEE_LOCAL_DENYLIST", raising=False)
    fake_email = "user" + "@" + "example.org"
    pii_manifest_path, _pii_manifest, pii_urls = _mini_manifest(
        tmp_path / "pii",
        expected_output={"issuer": fake_email, "items": []},
    )
    pii_data = tmp_path / "pii_data"
    pii_transport = httpx.MockTransport(
        lambda req: httpx.Response(200, content=pii_urls[str(req.url)])
    )
    with pytest.raises(ScreenFailureError) as pii_exc:
        fetch_external(
            ROOT,
            manifest_path=pii_manifest_path,
            data_dir=pii_data,
            transport=pii_transport,
            verify_pinned=False,
            extract_pages=_fake_pages,
        )
    assert fake_email not in str(pii_exc.value)
    assert any(
        hit.source == "expected_output" and hit.category == "pii:email"
        for hit in pii_exc.value.hits
    )
    # The committed denylists load cleanly and carry no crackable hashes.
    assert load_external_denylist(ROOT).entries == {}


def test_external_denylist_merges_forbidden_domain_and_local_terms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    salt = "11" * 32  # synthetic; the committed denylists hold no entries
    ext_entries = [{"category": "cat_a_core_terms", "sha256": ngram_hash(salt, "alphaterm")}]
    repo_entries = [
        {"category": "forbidden_domain", "sha256": ngram_hash(salt, "betaterm")},
        {"category": "other_category", "sha256": ngram_hash(salt, "gammaterm")},
    ]
    for rel, entries in (
        ("evals/external/screen_denylist.json", ext_entries),
        ("tools/denylist.json", repo_entries),
    ):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"format": 1, "salt": salt, "entries": entries, "exemptions": []}
        path.write_text(json.dumps(payload), encoding="utf-8")
    local = tmp_path / "local_terms.txt"
    local.write_text("deltaterm\n", encoding="utf-8")
    monkeypatch.setenv("DEE_LOCAL_DENYLIST", str(local))

    merged = load_external_denylist(tmp_path)

    assert merged.salt == salt
    assert merged.entries == {
        ngram_hash(salt, "alphaterm"): "cat_a_core_terms",
        ngram_hash(salt, "betaterm"): "forbidden_domain",
        ngram_hash(salt, "deltaterm"): "local",
    }


# --- External run + isolated scorer wrapper (100% offline) --------------------------------------


def _write_fake_scorer(path: Path) -> list[str]:
    path.write_text(
        """
import argparse, json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--input", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args()
jobs = json.loads(args.input.read_text())
results = []
for job in jobs:
    expected = json.loads(Path(job["test_json_path"]).read_text())["expected_output"]
    pred = job["prediction"]
    exact = pred == expected
    if exact:
        p, r, f1 = 1.0, 1.0, 1.0
    elif job.get("arm") == "llm_only_verified":
        p, r, f1 = 1.0, 0.75, 0.857143
    else:
        p, r, f1 = 0.75, 0.75, 0.75
    results.append({
        "doc_id": job["doc_id"],
        "arm": job.get("arm"),
        "scorable": True,
        "n_field_rules": 4,
        "precision": p,
        "recall": r,
        "f1": f1,
        "runtime_ms": 1.0,
    })
payload = {"scorer_package": "llama-extract-bench==1.0.0", "results": results}
args.output.write_text(json.dumps(payload))
""".strip()
        + "\n",
        encoding="utf-8",
    )
    return [sys.executable, str(path)]


def test_external_run_requires_max_usd_for_live_and_scores_reproducible_false(
    tmp_path: Path,
) -> None:
    repo = Repo(tmp_path / "repo")
    # Copy pricing + external denylist into test repo (Repo already seeds an unsealed lock).
    repo.write("evals/pricing.toml", (ROOT / "evals/pricing.toml").read_text(encoding="utf-8"))
    repo.write(
        "evals/external/screen_denylist.json",
        (ROOT / "evals/external/screen_denylist.json").read_text(encoding="utf-8"),
    )
    repo.write("tools/denylist.json", (ROOT / "tools/denylist.json").read_text(encoding="utf-8"))
    repo.commit("seed")

    manifest_path, _, url_map = _mini_manifest(tmp_path)
    data_dir = tmp_path / "ext_data"
    fetch_external(
        repo.root,
        manifest_path=manifest_path,
        data_dir=data_dir,
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, content=url_map[str(req.url)])
        ),
        verify_pinned=False,
        extract_pages=_fake_pages,
    )

    spec = ExternalRunSpec(arms=("llm_only", "llm_only_verified"), model="gpt-6-luna")
    with pytest.raises(ValueError, match="--max-usd"):
        run_external(spec, repo.root, provider_mode="live", manifest_path=manifest_path)

    # Record once over a mock LLM transport: one verified leaf + one unverified leaf (hallucinated).
    wrapped_reply = {
        "issuer": {"value": "Northwind Corp", "evidence": ["Issuer: Northwind Corp."]},
        "items": [
            {
                "code": {"value": "A-100", "evidence": ["Line item code A-100"]},
                "amount": {"value": 999.0, "evidence": ["Line item code A-100 priced at $42.50"]},
                "flag": {"value": True, "evidence": []},
            }
        ],
    }

    def llm_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        is_probe = body.get("response_format", {}).get("json_schema", {}).get("name") == "probe"
        content = json.dumps({"ok": True}) if is_probe else json.dumps(wrapped_reply)
        return httpx.Response(
            200,
            json={
                "model": "gpt-6-luna-2026-11-01",
                "choices": [{"finish_reason": "stop", "message": {"content": content}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 45},
            },
        )

    cassette_path = tmp_path / "ext_cassette.jsonl.gz"
    live = LiveProvider(httpx.MockTransport(llm_handler), "https://llm.invalid", "test-key")
    with pytest.raises(ValueError, match="external spend cap"):
        run_external(spec, repo.root, provider_mode="live", max_usd=Decimal("0.50"), live=live)
    capped = lock.set_cap(lock.load_lock(repo.root), scope="external", usd=Decimal("0.50"))
    lock.save_lock(repo.root, capped)
    repo.commit("approve the external cap")
    with pytest.raises(ValueError, match="exceeds the owner-approved external spend cap"):
        run_external(spec, repo.root, provider_mode="live", max_usd=Decimal("0.51"), live=live)
    summary = run_external(
        spec,
        repo.root,
        provider_mode="live",
        manifest_path=manifest_path,
        data_dir=data_dir,
        cassette_path=cassette_path,
        max_usd=Decimal("0.50"),
        live=live,
        verify_pinned=False,
        extract_pages=_fake_pages,
    )
    assert summary.n_documents == 1
    assert summary.downgraded_leaves == 1  # amount=999.0 failed verify_leaf -> null

    bundle = json.loads((summary.run_dir / "predictions.json").read_bytes())
    assert bundle["arms"]["llm_only"][0]["prediction"]["items"][0]["amount"] == 999.0
    assert bundle["arms"]["llm_only_verified"][0]["prediction"]["items"][0]["amount"] is None

    # Score via isolated worker -> EvalReport(split="external_q60", reproducible_offline=False).
    scorer_cmd = _write_fake_scorer(tmp_path / "fake_scorer.py")
    report, written = score_external_run(summary.run_dir, repo.root, scorer_cmd=scorer_cmd)
    assert report.split == "external_q60"
    assert report.stamp.reproducible_offline is False
    assert report.stamp.scorer_version == PINNED_SCORER_PACKAGE
    assert set(report.metrics.arms) == {"llm_only", "llm_only_verified"}
    assert [c.hypothesis_id for c in report.contrasts] == ["H5.f1", "H5.precision"]
    repo.commit("add external report")
    # verify_results accepts reproducible_offline=False reports cleanly without re-running!
    assert verify_results(repo.root) == []
    assert written.is_file()

    # Smoke score writes only to scratch/ and achieves F1 = 1.000000 on expected_output.
    smoke = smoke_score_expected(
        repo.root,
        manifest_path=manifest_path,
        data_dir=data_dir,
        verify_pinned=False,
        scorer_cmd=scorer_cmd,
    )
    assert smoke.mean_f1 == Decimal("1.000000")
    assert smoke.min_f1 == Decimal("1.000000")
    assert SCRATCH.as_posix() in smoke.scratch_path.as_posix()

    # CLI wiring smoke: `python -m evals external score` without --run-dir or --smoke exits 2.
    assert evals_main(["external", "score", "--root", str(repo.root)]) == 2
