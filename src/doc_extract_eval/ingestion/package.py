"""The two public entry points: `ingest_package` and `count_workbook_cells` (SPEC §4.1, §4.3)."""

from __future__ import annotations

import hashlib
import io
import unicodedata
from collections.abc import Sequence
from typing import BinaryIO

from doc_extract_eval.domain.models import (
    DocumentIR,
    IngestionFinding,
    TextDocIR,
    TextMediaType,
    WorkbookIR,
)
from doc_extract_eval.domain.semantic import build_document_ir
from doc_extract_eval.domain.text import normalize_text, segment_sentences

from .archive import Archive, Budget
from .errors import DocumentLimitError, MalformedPackageError, TextDecodeError
from .limits import IngestionLimits, InputFile, WorkbookScanStats
from .workbook import count_cells, read_workbook

TEXT_MEDIA_TYPES: dict[str, TextMediaType] = {".txt": "text/plain", ".md": "text/markdown"}
HASH_CHUNK = 1 << 20


def doc_id_of(name: str) -> str:
    """The NFC-normalized basename of an upload's file name (SPEC §4.4)."""
    doc_id = unicodedata.normalize("NFC", name.replace("\\", "/").rpartition("/")[2])
    if doc_id in ("", ".", ".."):
        raise MalformedPackageError("a file name has no basename", reason="doc_id")
    return doc_id


def _stream(content: bytes | BinaryIO) -> BinaryIO:
    if isinstance(content, bytes):
        return io.BytesIO(content)
    content.seek(0)
    return content


def _read_text(doc_id: str, media_type: TextMediaType, file: InputFile, limit: int) -> TextDocIR:
    data = _stream(file.content).read(limit + 1)
    if len(data) > limit:
        raise DocumentLimitError(
            f"{doc_id}: text document larger than {limit} bytes", doc_id=doc_id, limit=limit
        )
    try:
        decoded = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise TextDecodeError(
            f"{doc_id}: not valid UTF-8 at byte {error.start}", doc_id=doc_id, offset=error.start
        ) from None
    text = normalize_text(decoded)
    return TextDocIR(
        doc_id=doc_id,
        media_type=media_type,
        text=text,
        sentences=segment_sentences(doc_id, text),
        page_offsets=None,
        byte_sha256=hashlib.sha256(data).hexdigest(),
    )


def _sha256(source: BinaryIO) -> str:
    digest = hashlib.sha256()
    source.seek(0)
    while chunk := source.read(HASH_CHUNK):
        digest.update(chunk)
    return digest.hexdigest()


def ingest_package(files: Sequence[InputFile], limits: IngestionLimits) -> DocumentIR:
    """Ingest one package: at most one workbook plus ``.txt`` / ``.md`` addenda.

    Raises an `IngestionError` subclass on any violation and never returns a
    partial IR. ``package_id`` is ``"pkg_"`` plus the first 32 hex digits of
    the semantic hash, so identical content always gets the same id.
    """
    budget = Budget(limits)
    if not files:
        raise MalformedPackageError("a package needs at least one document", reason="empty")
    seen: set[str] = set()
    texts: list[tuple[str, TextMediaType, InputFile]] = []
    workbooks: list[tuple[str, InputFile]] = []
    for file in files:
        doc_id = doc_id_of(file.name)
        if doc_id in seen:
            raise MalformedPackageError("two documents share a doc_id", reason="duplicate_doc_id")
        seen.add(doc_id)
        suffix = "." + doc_id.rpartition(".")[2].lower() if "." in doc_id else ""
        media_type = TEXT_MEDIA_TYPES.get(suffix)
        if media_type is None:
            workbooks.append((doc_id, file))
        else:
            texts.append((doc_id, media_type, file))
    if len(workbooks) > 1:
        raise MalformedPackageError("a package holds at most one workbook", reason="workbooks")
    if len(texts) > limits.max_text_docs:
        raise DocumentLimitError(
            f"more than {limits.max_text_docs} text documents",
            documents=len(texts),
            limit=limits.max_text_docs,
        )
    text_irs = [
        _read_text(doc_id, media_type, file, limits.max_text_bytes)
        for doc_id, media_type, file in sorted(texts, key=lambda entry: entry[0])
    ]
    workbook: WorkbookIR | None = None
    findings: tuple[IngestionFinding, ...] = ()
    if workbooks:
        doc_id, file = workbooks[0]
        source = _stream(file.content)
        archive = Archive(source, limits, budget)
        workbook, findings = read_workbook(archive, budget, doc_id, _sha256(source))
    ir = build_document_ir("pending", workbook, text_irs, findings)
    return ir.model_copy(update={"package_id": "pkg_" + ir.semantic_sha256[:32]})


def count_workbook_cells(source: bytes | BinaryIO, limits: IngestionLimits) -> WorkbookScanStats:
    """Counting mode: the same preflight and row stream as `ingest_package`, no IR (SPEC §4.2)."""
    budget = Budget(limits)
    return count_cells(Archive(_stream(source), limits, budget), budget)
