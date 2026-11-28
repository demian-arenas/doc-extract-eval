"""Ingestion inputs, limits, and counting-mode statistics (SPEC §3, §4.1)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import BinaryIO, Literal

from doc_extract_eval.domain.canonical import canonical_sha256
from doc_extract_eval.domain.models import DomainModel, NonNegInt, PositiveDec, PositiveInt

MIB = 1 << 20


class IngestionLimits(DomainModel):
    """Hard bounds for one package. Benchmark harnesses raise them explicitly.

    ``max_upload_bytes`` is enforced by the API's stream counter before
    ingestion starts; it lives here so that ``limits_sha`` covers it.
    """

    max_upload_bytes: PositiveInt = 32 * MIB
    max_workbook_bytes: PositiveInt = 25 * MIB
    max_zip_members: PositiveInt = 2_000
    max_declared_part_bytes: PositiveInt = 128 * MIB
    max_declared_total_bytes: PositiveInt = 512 * MIB
    max_compression_ratio: PositiveInt = 200
    max_inflated_part_bytes: PositiveInt = 128 * MIB
    max_inflated_total_bytes: PositiveInt = 512 * MIB
    max_cells: PositiveInt = 1_000_000
    max_sheets: PositiveInt = 256
    wall_clock_budget_s: PositiveDec = Decimal(30)
    max_text_docs: NonNegInt = 20
    max_text_bytes: PositiveInt = MIB

    @property
    def limits_sha(self) -> str:
        """SHA-256 of the canonical limits; part of run identity (`RunConfig.limits_sha`)."""
        return canonical_sha256(self)


@dataclass(frozen=True)
class InputFile:
    """One uploaded document: its file name and its bytes, or a seekable binary stream.

    The ``doc_id`` is the NFC-normalized basename of ``name``. ``.txt`` and
    ``.md`` files are text addenda; any other file is read as a workbook.
    Ingestion reads a stream without closing it.
    """

    name: str
    content: bytes | BinaryIO


SheetState = Literal["visible", "hidden", "veryHidden"]


class SheetScanStats(DomainModel):
    name: str
    position: NonNegInt
    state: SheetState
    cells: NonNegInt  # non-empty cells
    rows: NonNegInt  # rows holding at least one non-empty cell
    hidden_rows: NonNegInt  # of those rows, the hidden ones
    styled_empty_cells: NonNegInt  # dropped `<c>` elements with no value and no formula
    declared_dimension: str | None
    observed_extent: str | None


class WorkbookScanStats(DomainModel):
    """Per-sheet counters from `count_workbook_cells`: the same preflight and row stream, no IR."""

    sheets: tuple[SheetScanStats, ...]
    inflated_bytes: NonNegInt  # bytes actually inflated from the parts that were read

    @property
    def cells(self) -> int:
        return sum(sheet.cells for sheet in self.sheets)
