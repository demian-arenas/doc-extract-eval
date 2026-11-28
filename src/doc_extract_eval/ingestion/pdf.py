"""Optional PDF page-text ingestion for the external benchmark track (SPEC §1, §4.3, §6.7).

PDF ingestion is outside the default runtime dependencies and imports
``pypdf==7.2.0`` lazily from the ``external`` extra so the default package
remains standard-library plus domain models only. Page texts are NFC-normalized
with LF line endings and joined with ``"\\n"``; ``page_offsets`` records the
document-wide character start of each 1-based page so every `SpanRef` and
`verify_leaf` quote resolution maps consistently to its page.
"""

from __future__ import annotations

import hashlib
import io
from bisect import bisect_right
from collections.abc import Sequence
from typing import Any, BinaryIO

from doc_extract_eval.domain.models import DocumentIR, SpanRef, TextDocIR
from doc_extract_eval.domain.semantic import build_document_ir
from doc_extract_eval.domain.text import normalize_text, segment_sentences

from .package import doc_id_of


class PdfExtraError(ImportError):
    """Raised when PDF ingestion is invoked without the optional ``external`` extra."""

    def __init__(self) -> None:
        super().__init__(
            "PDF text ingestion requires the optional 'external' extra (pypdf==7.2.0). "
            "Fix: run with `uv run --extra external ...` or install `doc-extract-eval[external]`."
        )


def _load_pypdf() -> Any:
    """Import ``pypdf`` lazily; raise `PdfExtraError` if the optional extra is absent."""
    try:
        import pypdf
    except ImportError as exc:
        raise PdfExtraError from exc
    return pypdf


def _read_bytes(source: bytes | BinaryIO) -> bytes:
    if isinstance(source, bytes):
        return source
    source.seek(0)
    return source.read()


def page_number_for(page_offsets: Sequence[int], offset: int) -> int | None:
    """1-based PDF page number for a document-wide character ``offset``."""
    if not page_offsets:
        return None
    return max(bisect_right(page_offsets, offset), 1)


def build_pdf_text_doc(
    name: str,
    pages: Sequence[str],
    byte_sha256: str,
) -> TextDocIR:
    """Build an ``application/pdf`` `TextDocIR` from already-extracted page texts.

    Each page is NFC-normalized with LF line endings and joined with ``"\\n"``.
    ``page_offsets[i]`` is the starting offset of 1-based page ``i + 1`` in
    ``TextDocIR.text``, and every sentence `SpanRef` carries document-wide
    offsets together with its 1-based ``page`` number.
    """
    doc_id = doc_id_of(name)
    normalized_pages = [normalize_text(page) for page in pages]
    offsets: list[int] = []
    cursor = 0
    for page in normalized_pages:
        offsets.append(cursor)
        cursor += len(page) + 1
    full_text = "\n".join(normalized_pages)
    page_offsets = tuple(offsets)
    sentences = tuple(
        SpanRef(
            doc_id=doc_id,
            page=page_number_for(page_offsets, span.start),
            start=span.start,
            end=span.end,
        )
        for span in segment_sentences(doc_id, full_text)
    )
    return TextDocIR(
        doc_id=doc_id,
        media_type="application/pdf",
        text=full_text,
        sentences=sentences,
        page_offsets=page_offsets,
        byte_sha256=byte_sha256,
    )


def build_pdf_document_ir(
    name: str,
    pages: Sequence[str],
    byte_sha256: str,
    *,
    package_id: str | None = None,
) -> DocumentIR:
    """Build a text-only `DocumentIR` (``workbook=None``) from extracted PDF page texts."""
    text_doc = build_pdf_text_doc(name, pages, byte_sha256)
    ir = build_document_ir("pending", None, (text_doc,), ())
    resolved_id = package_id if package_id is not None else "pkg_" + ir.semantic_sha256[:32]
    return ir.model_copy(update={"package_id": resolved_id})


def extract_pdf_pages(source: bytes | BinaryIO) -> tuple[tuple[str, ...], str]:
    """Extract per-page text via ``pypdf`` and return ``(pages, byte_sha256)``."""
    raw = _read_bytes(source)
    digest = hashlib.sha256(raw).hexdigest()
    pypdf = _load_pypdf()
    reader = pypdf.PdfReader(io.BytesIO(raw), strict=False)
    pages: list[str] = []
    for page in reader.pages:
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        pages.append(text)
    return tuple(pages), digest


def read_pdf_text(name: str, content: bytes | BinaryIO) -> TextDocIR:
    """Extract page text from PDF bytes/stream into an ``application/pdf`` `TextDocIR`."""
    pages, digest = extract_pdf_pages(content)
    return build_pdf_text_doc(name, pages, digest)


def ingest_pdf(
    name: str,
    content: bytes | BinaryIO,
    *,
    package_id: str | None = None,
) -> DocumentIR:
    """Ingest one PDF document into a text-only `DocumentIR` (external track only)."""
    pages, digest = extract_pdf_pages(content)
    return build_pdf_document_ir(name, pages, digest, package_id=package_id)
