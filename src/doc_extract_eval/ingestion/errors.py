"""The typed ingestion error taxonomy (SPEC §3).

Every failure raises a subclass of `IngestionError` that carries a stable
``code``, an HTTP status, and a ``detail`` dict. The detail names parts, cells,
sizes, and limits, never document content. A failed ingestion never returns a
partial `DocumentIR`.
"""

from __future__ import annotations

from typing import ClassVar

Detail = str | int | None


class IngestionError(Exception):
    """Base of every ingestion failure."""

    code: ClassVar[str] = "ingestion.error"
    http_status: ClassVar[int] = 422

    def __init__(self, message: str, **detail: Detail) -> None:
        super().__init__(message)
        self.message = message
        self.detail: dict[str, Detail] = detail


class NotZipError(IngestionError):
    code = "ingestion.not_zip"
    http_status = 415


class LegacyOrEncryptedError(IngestionError):
    """A CFB container (legacy ``.xls`` or an encrypted workbook) or an encrypted ZIP member."""

    code = "ingestion.legacy_or_encrypted"
    http_status = 415


class UnsupportedWorkbookError(IngestionError):
    """A macro-enabled workbook, a non-spreadsheet package, or an unsupported compression method."""

    code = "ingestion.unsupported_workbook"
    http_status = 415


class CorruptZipError(IngestionError):
    """A CRC or size lie, or a structurally broken archive."""

    code = "ingestion.corrupt_zip"
    http_status = 422


class MissingPartError(IngestionError):
    code = "ingestion.missing_part"
    http_status = 422


class MalformedPackageError(IngestionError):
    """A rels target outside the package, a duplicate ``doc_id``, or a broken package graph."""

    code = "ingestion.malformed_package"
    http_status = 422


class MalformedXMLError(IngestionError):
    """XML that does not parse, or parses into content that breaks the OOXML rules the IR needs."""

    code = "ingestion.malformed_xml"
    http_status = 422


class ForbiddenDTDError(IngestionError):
    code = "ingestion.forbidden_dtd"
    http_status = 422


class TextDecodeError(IngestionError):
    code = "ingestion.text_decode"
    http_status = 422


class DocumentLimitError(IngestionError):
    """``max_workbook_bytes``, ``max_text_docs``, or ``max_text_bytes`` exceeded."""

    code = "ingestion.limit.documents"
    http_status = 413


class DecompressedLimitError(IngestionError):
    """A declared (preflight) or actually inflated (streaming) size above its cap."""

    code = "ingestion.limit.decompressed"
    http_status = 413


class CompressionRatioError(IngestionError):
    code = "ingestion.limit.compression_ratio"
    http_status = 413


class CellLimitError(IngestionError):
    code = "ingestion.limit.cells"
    http_status = 413


class SheetLimitError(IngestionError):
    code = "ingestion.limit.sheets"
    http_status = 413


class MemberLimitError(IngestionError):
    code = "ingestion.limit.members"
    http_status = 413


class WallClockLimitError(IngestionError):
    code = "ingestion.limit.wall_clock"
    http_status = 413


ERRORS: tuple[type[IngestionError], ...] = (
    NotZipError,
    LegacyOrEncryptedError,
    UnsupportedWorkbookError,
    CorruptZipError,
    MissingPartError,
    MalformedPackageError,
    MalformedXMLError,
    ForbiddenDTDError,
    TextDecodeError,
    DocumentLimitError,
    DecompressedLimitError,
    CompressionRatioError,
    CellLimitError,
    SheetLimitError,
    MemberLimitError,
    WallClockLimitError,
)
