"""Package rules: document naming, text addenda, and limits identity (SPEC §3, §4.3, §4.4)."""

from __future__ import annotations

import io
import unicodedata
from decimal import Decimal

import pytest

from doc_extract_eval.domain.canonical import sha256_hex
from doc_extract_eval.domain.models import DocumentIR
from doc_extract_eval.ingestion import (
    DocumentLimitError,
    IngestionLimits,
    InputFile,
    MalformedPackageError,
    TextDecodeError,
    UnsupportedWorkbookError,
    ingest_package,
)
from evals.synth.hostile import CASES
from tests.ooxml_support import one_sheet

WORKBOOK = one_sheet('<row r="1"><c r="A1"><v>1</v></c></row>')
DEFAULT_LIMITS_SHA = "d17bf33116c6767fbd4a4c167968b59c7e8ea9597a36e46e9dcbfd09d1f5a48a"


def ingest(*files: InputFile, limits: IngestionLimits | None = None) -> DocumentIR:
    return ingest_package(list(files), limits or IngestionLimits())


def test_doc_ids_are_nfc_basenames_and_fix_document_order() -> None:
    decomposed = unicodedata.normalize("NFD", "Precios año.xlsx")
    ir = ingest(
        InputFile(f"uploads/vendor/{decomposed}", WORKBOOK),
        InputFile("C:\\mail\\b-note.md", b"# Note\r\nSecond line."),
        InputFile("a-note.txt", io.BytesIO(b"Set qty to 5; then ship.")),
    )
    assert ir.workbook is not None
    assert ir.workbook.doc_id == "Precios año.xlsx"
    assert [(t.doc_id, t.media_type) for t in ir.texts] == [
        ("a-note.txt", "text/plain"),
        ("b-note.md", "text/markdown"),
    ]
    reordered = ingest(
        InputFile("a-note.txt", b"Set qty to 5; then ship."),
        InputFile("b-note.md", b"# Note\r\nSecond line."),
        InputFile(f"elsewhere/{decomposed}", WORKBOOK),
    )
    assert reordered.semantic_sha256 == ir.semantic_sha256
    renamed = ingest(InputFile("other.xlsx", WORKBOOK), InputFile("a-note.txt", b"x"))
    assert renamed.semantic_sha256 != ir.semantic_sha256


def test_text_addenda_are_normalized_segmented_and_hashed_as_uploaded() -> None:
    raw = "Line one.\r\nCafe\u0301 price 12.50 stays; next\rDone".encode()
    ir = ingest(InputFile("terms.txt", raw))
    assert ir.workbook is None
    [text] = ir.texts
    assert text.text == "Line one.\nCafé price 12.50 stays; next\nDone"
    assert [text.text[s.start : s.end] for s in text.sentences] == [
        "Line one.",
        "Café price 12.50 stays;",
        "next\nDone",
    ]
    assert text.byte_sha256 == sha256_hex(raw)


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ([InputFile("a/q.xlsx", WORKBOOK), InputFile("b/q.xlsx", WORKBOOK)], "duplicate_doc_id"),
        ([InputFile("q.xlsx", WORKBOOK), InputFile("r.xlsx", WORKBOOK)], "workbooks"),
        ([InputFile("notes/", b"x")], "doc_id"),
        ([InputFile("..", b"x")], "doc_id"),
        ([], "empty"),
    ],
)
def test_malformed_packages_are_rejected(files: list[InputFile], reason: str) -> None:
    with pytest.raises(MalformedPackageError) as raised:
        ingest(*files)
    assert raised.value.detail["reason"] == reason


def test_rels_outside_the_package_and_macros_are_rejected() -> None:
    by_name = {case.name: case for case in CASES}
    with pytest.raises(MalformedPackageError):
        ingest(InputFile("q.xlsx", by_name["rels_outside_package"].build()))
    with pytest.raises(UnsupportedWorkbookError):
        ingest(InputFile("q.xlsm", by_name["macro_enabled"].build()))


def test_non_utf8_addenda_raise_with_the_byte_offset() -> None:
    with pytest.raises(TextDecodeError) as raised:
        ingest(InputFile("terms.txt", "Price: 10 €".encode("cp1252")))
    assert raised.value.detail == {"doc_id": "terms.txt", "offset": 10}
    assert raised.value.http_status == 422


def test_text_limits_raise_document_limit_errors() -> None:
    limits = IngestionLimits(max_text_docs=1, max_text_bytes=8)
    with pytest.raises(DocumentLimitError):
        ingest(InputFile("a.txt", b"1"), InputFile("b.txt", b"2"), limits=limits)
    with pytest.raises(DocumentLimitError):
        ingest(InputFile("a.txt", b"123456789"), limits=limits)
    assert ingest(InputFile("a.txt", b"12345678"), limits=limits).texts[0].text == "12345678"


def test_limits_sha_is_pinned_and_covers_every_limit() -> None:
    assert IngestionLimits().limits_sha == DEFAULT_LIMITS_SHA
    assert IngestionLimits(wall_clock_budget_s=Decimal("30.0")).limits_sha == DEFAULT_LIMITS_SHA
    changed = {
        IngestionLimits(**{name: getattr(IngestionLimits(), name) + 1}).limits_sha
        for name in IngestionLimits.model_fields
    }
    assert len(changed) == len(IngestionLimits.model_fields)
    assert DEFAULT_LIMITS_SHA not in changed
