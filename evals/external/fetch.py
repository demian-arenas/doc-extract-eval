"""Opt-in per-file HTTPS fetcher and mechanical screen for ExtractBench (SPEC §6.7).

Downloads only the pinned ``q60_strict_clean`` files over plain HTTPS from
``llamaindex/ExtractBench`` at revision ``cf8568882e56774bc550a58e054d88620176eb27``.
``trust_remote_code`` is never used, every file's SHA-256 is verified before it
is accepted, any tampered or mismatched file is immediately deleted and aborts
the fetch, and excluded documents never reach disk.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import httpx

from doc_extract_eval.ingestion.pdf import extract_pdf_pages

from .select import (
    DEFAULT_DATA_DIR,
    DEFAULT_MANIFEST,
    PINNED_DATASET_REVISION,
    ExternalDocEntry,
    ExternalManifest,
    ScreenHit,
    load_external_denylist,
    load_manifest,
    screen_document,
)

HF_DATASET_BASE = "https://huggingface.co/datasets"
FETCH_TIMEOUT_S = 60.0
STREAM_CHUNK_BYTES = 1 << 16


class FetchError(RuntimeError):
    """A pinned external file could not be retrieved cleanly over HTTPS."""


class HashMismatchError(FetchError):
    """A fetched or cached file failed SHA-256 verification and was removed."""

    def __init__(self, path: Path, expected: str, actual: str) -> None:
        super().__init__(
            f"SHA-256 mismatch for {path.name}: expected {expected}, got {actual} (file removed)"
        )
        self.path = path
        self.expected = expected
        self.actual = actual


class ScreenFailureError(RuntimeError):
    """Confidentiality or PII screen detected at least one hit and aborted."""

    def __init__(self, hits: list[ScreenHit]) -> None:
        summary = ", ".join(str(hit) for hit in hits[:5])
        suffix = f" (+{len(hits) - 5} more)" if len(hits) > 5 else ""
        super().__init__(f"external screen failed with {len(hits)} hit(s): {summary}{suffix}")
        self.hits = tuple(hits)


@dataclass(frozen=True)
class FetchSummary:
    """Outcome of ``external fetch``."""

    manifest_id: str
    manifest_sha256: str
    n_documents: int
    downloaded_files: int
    cached_files: int
    screened_documents: int


@dataclass(frozen=True)
class ScreenSummary:
    """Outcome of ``external screen``."""

    manifest_id: str
    manifest_sha256: str
    screened_documents: int
    hits: tuple[ScreenHit, ...]


def resolve_file_url(repo: str, revision: str, rel_path: str) -> str:
    """Build the pinned HTTPS URL for one file in a Hugging Face dataset repository."""
    if not revision or "/" in revision or ".." in revision:
        raise FetchError(f"invalid dataset revision: {revision!r}")
    encoded = quote(rel_path.lstrip("/"), safe="/")
    url = f"{HF_DATASET_BASE}/{repo}/resolve/{revision}/{encoded}"
    if not url.startswith("https://"):
        raise FetchError(f"external fetch requires HTTPS, got {url!r}")
    return url


def case_paths(data_dir: Path, doc_id: str) -> tuple[Path, Path]:
    """Return ``(pdf_path, test_json_path)`` under ``data_dir/cases/<doc_id>/``."""
    parts = Path(doc_id).parts
    if not parts or Path(doc_id).is_absolute() or any(part in {"", ".", ".."} for part in parts):
        raise FetchError(f"unsafe document ID for local storage: {doc_id!r}")
    case_dir = data_dir / "cases" / doc_id
    return case_dir / "document.pdf", case_dir / "reference.test.json"


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(STREAM_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_or_remove(path: Path, expected_sha256: str) -> None:
    actual = _file_sha256(path)
    if actual != expected_sha256:
        path.unlink(missing_ok=True)
        raise HashMismatchError(path, expected_sha256, actual)


def _download_verified(
    client: httpx.Client,
    url: str,
    dest: Path,
    expected_sha256: str,
) -> bool:
    """Ensure ``dest`` exists with exact ``expected_sha256``; return True if downloaded.

    A tampered cached file or a mismatched download is deleted before raising
    `HashMismatchError`, so corrupt or wrong-hash bytes never remain on disk.
    """
    if dest.is_file():
        _verify_or_remove(dest, expected_sha256)
        return False

    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    part.unlink(missing_ok=True)
    digest = hashlib.sha256()
    try:
        with client.stream("GET", url, follow_redirects=True) as response:
            if response.status_code != 200:
                raise FetchError(f"HTTP {response.status_code} fetching {url}")
            with part.open("wb") as handle:
                for chunk in response.iter_bytes(chunk_size=STREAM_CHUNK_BYTES):
                    if chunk:
                        handle.write(chunk)
                        digest.update(chunk)
    except Exception:
        part.unlink(missing_ok=True)
        raise

    actual = digest.hexdigest()
    if actual != expected_sha256:
        part.unlink(missing_ok=True)
        dest.unlink(missing_ok=True)
        raise HashMismatchError(dest, expected_sha256, actual)
    part.replace(dest)
    return True


def _check_no_unmanifested_cases(manifest: ExternalManifest, data_dir: Path) -> None:
    cases_root = data_dir / "cases"
    if not cases_root.is_dir():
        return
    allowed = {
        path.resolve() for doc in manifest.documents for path in case_paths(data_dir, doc.id)
    }
    for path in sorted(cases_root.rglob("*")):
        if path.is_file() and path.resolve() not in allowed:
            raise FetchError(
                f"unmanifested file found under {cases_root}: {path.relative_to(cases_root)}"
            )


def _extract_pages_quiet(pdf_bytes: bytes) -> tuple[str, ...]:
    logger = logging.getLogger("pypdf")
    previous = logger.level
    logger.setLevel(logging.ERROR)
    try:
        pages, _ = extract_pdf_pages(pdf_bytes)
        return pages
    finally:
        logger.setLevel(previous)


def screen_fetched_corpus(
    manifest: ExternalManifest,
    data_dir: Path,
    root: Path | None = None,
    *,
    extract_pages: Callable[[bytes], tuple[str, ...]] | None = None,
) -> ScreenSummary:
    """Re-verify SHA-256s and run the confidentiality + PII screen over every fetched doc.

    Aborts with `ScreenFailureError` on any hit over ID/path, extracted PDF
    page text, ``data_schema``, or ``expected_output``.
    """
    _check_no_unmanifested_cases(manifest, data_dir)
    denylist = load_external_denylist(root)
    page_reader = extract_pages or _extract_pages_quiet
    all_hits: list[ScreenHit] = []

    for doc in manifest.documents:
        pdf_path, test_path = case_paths(data_dir, doc.id)
        if not pdf_path.is_file() or not test_path.is_file():
            raise FetchError(
                f"missing fetched files for {doc.id} under {data_dir}; run `external fetch` first"
            )
        _verify_or_remove(pdf_path, doc.pdf_sha256)
        _verify_or_remove(test_path, doc.test_json_sha256)

        test_data = json.loads(test_path.read_bytes())
        schema_text = json.dumps(test_data.get("data_schema") or {}, ensure_ascii=False)
        expected_text = json.dumps(test_data.get("expected_output") or {}, ensure_ascii=False)
        pages = page_reader(pdf_path.read_bytes())

        hits = screen_document(
            doc_id=doc.id,
            pdf_rel_path=doc.pdf_path,
            page_texts=pages,
            data_schema_text=schema_text,
            expected_output_text=expected_text,
            denylist=denylist,
        )
        all_hits.extend(hits)

    if all_hits:
        raise ScreenFailureError(all_hits)
    return ScreenSummary(
        manifest_id=manifest.manifest_id,
        manifest_sha256=manifest.manifest_sha256,
        screened_documents=len(manifest.documents),
        hits=(),
    )


def fetch_doc_pair(
    client: httpx.Client,
    manifest: ExternalManifest,
    doc: ExternalDocEntry,
    data_dir: Path,
) -> tuple[int, int]:
    """Fetch and verify ``(document.pdf, reference.test.json)`` for one manifest entry."""
    pdf_dest, test_dest = case_paths(data_dir, doc.id)
    pdf_url = resolve_file_url(manifest.dataset_repo, manifest.dataset_revision, doc.pdf_path)
    test_url = resolve_file_url(
        manifest.dataset_repo, manifest.dataset_revision, doc.test_json_path
    )
    downloaded = 0
    cached = 0
    for url, dest, sha in (
        (pdf_url, pdf_dest, doc.pdf_sha256),
        (test_url, test_dest, doc.test_json_sha256),
    ):
        if _download_verified(client, url, dest, sha):
            downloaded += 1
        else:
            cached += 1
    return downloaded, cached


def fetch_external(
    root: Path,
    *,
    manifest_path: Path | None = None,
    data_dir: Path | None = None,
    transport: httpx.BaseTransport | None = None,
    run_screen: bool = True,
    verify_pinned: bool = True,
    extract_pages: Callable[[bytes], tuple[str, ...]] | None = None,
    progress: Callable[[str], None] | None = None,
) -> FetchSummary:
    """Download every file in the pinned manifest over HTTPS, verify SHA-256s, and screen."""
    resolved_manifest = manifest_path or (root / DEFAULT_MANIFEST)
    manifest = load_manifest(resolved_manifest, verify_pinned=verify_pinned)
    if verify_pinned and manifest.dataset_revision != PINNED_DATASET_REVISION:
        raise FetchError(f"dataset_revision must be pinned to {PINNED_DATASET_REVISION}")
    target_dir = data_dir or (root / DEFAULT_DATA_DIR)
    target_dir.mkdir(parents=True, exist_ok=True)

    downloaded = 0
    cached = 0
    with httpx.Client(transport=transport, timeout=FETCH_TIMEOUT_S) as client:
        for index, doc in enumerate(manifest.documents, start=1):
            dl, ch = fetch_doc_pair(client, manifest, doc, target_dir)
            downloaded += dl
            cached += ch
            if progress is not None and (index % 15 == 0 or index == len(manifest.documents)):
                progress(
                    f"external fetch: {index}/{len(manifest.documents)} docs "
                    f"({downloaded} downloaded, {cached} cached)"
                )

    screened = 0
    if run_screen:
        summary = screen_fetched_corpus(
            manifest, target_dir, root=root, extract_pages=extract_pages
        )
        screened = summary.screened_documents
    return FetchSummary(
        manifest_id=manifest.manifest_id,
        manifest_sha256=manifest.manifest_sha256,
        n_documents=len(manifest.documents),
        downloaded_files=downloaded,
        cached_files=cached,
        screened_documents=screened,
    )
