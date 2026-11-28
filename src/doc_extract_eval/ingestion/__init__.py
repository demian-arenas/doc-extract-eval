"""Bounded-memory ingestion of procurement packages into `DocumentIR` (SPEC §3, §4).

Two entry points, `ingest_package` and `count_workbook_cells`, plus the typed
error taxonomy. The package depends on `doc_extract_eval.domain` and the
standard library only.
"""

from .errors import (
    ERRORS,
    CellLimitError,
    CompressionRatioError,
    CorruptZipError,
    DecompressedLimitError,
    DocumentLimitError,
    ForbiddenDTDError,
    IngestionError,
    LegacyOrEncryptedError,
    MalformedPackageError,
    MalformedXMLError,
    MemberLimitError,
    MissingPartError,
    NotZipError,
    SheetLimitError,
    TextDecodeError,
    UnsupportedWorkbookError,
    WallClockLimitError,
)
from .limits import IngestionLimits, InputFile, SheetScanStats, WorkbookScanStats
from .package import count_workbook_cells, ingest_package

__all__ = [
    "ERRORS",
    "CellLimitError",
    "CompressionRatioError",
    "CorruptZipError",
    "DecompressedLimitError",
    "DocumentLimitError",
    "ForbiddenDTDError",
    "IngestionError",
    "IngestionLimits",
    "InputFile",
    "LegacyOrEncryptedError",
    "MalformedPackageError",
    "MalformedXMLError",
    "MemberLimitError",
    "MissingPartError",
    "NotZipError",
    "SheetLimitError",
    "SheetScanStats",
    "TextDecodeError",
    "UnsupportedWorkbookError",
    "WallClockLimitError",
    "WorkbookScanStats",
    "count_workbook_cells",
    "ingest_package",
]
