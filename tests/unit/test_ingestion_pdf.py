"""Offline unit tests for PDF text ingestion and page-offset `verify_leaf` resolution."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest

from doc_extract_eval.domain.canonical import sha256_hex
from doc_extract_eval.extraction.verify import DocumentIndex, verify_leaf
from doc_extract_eval.ingestion.pdf import (
    PdfExtraError,
    build_pdf_document_ir,
    build_pdf_text_doc,
    ingest_pdf,
    page_number_for,
)

DIGEST = sha256_hex(b"constructed-pdf-fixture")


def test_build_pdf_text_doc_sets_document_wide_offsets_and_1_based_pages() -> None:
    pages = [
        "Report Header.\r\nTotal revenue was $1,234.50.",
        "Second page note.\nAuditor: Example LLP.",
        "Third page.\nNet income: 420.00.",
    ]
    doc = build_pdf_text_doc("dir/sub/report.pdf", pages, DIGEST)
    assert doc.doc_id == "report.pdf"
    assert doc.media_type == "application/pdf"
    assert doc.byte_sha256 == DIGEST
    assert doc.page_offsets is not None
    assert len(doc.page_offsets) == 3
    assert doc.page_offsets[0] == 0

    p1_off, p2_off, p3_off = doc.page_offsets
    assert doc.text[p1_off : p2_off - 1] == "Report Header.\nTotal revenue was $1,234.50."
    assert doc.text[p2_off : p3_off - 1] == "Second page note.\nAuditor: Example LLP."
    assert doc.text[p3_off:] == "Third page.\nNet income: 420.00."

    for span in doc.sentences:
        assert span.doc_id == "report.pdf"
        assert span.page == page_number_for(doc.page_offsets, span.start)
        assert span.page in {1, 2, 3}
        assert doc.text[span.start : span.end]

    by_text = {doc.text[s.start : s.end]: s.page for s in doc.sentences}
    assert by_text["Total revenue was $1,234.50."] == 1
    assert by_text["Auditor: Example LLP."] == 2
    assert by_text["Net income: 420.00."] == 3


def test_verify_leaf_resolves_quotes_with_document_wide_offsets_and_page_numbers() -> None:
    pages = [
        "Page one summary. Revenue reached $1,234.50.",
        "Page two detail. Prepared by Example LLP in fiscal 2025.",
    ]
    ir = build_pdf_document_ir("filing.pdf", pages, DIGEST)
    assert ir.workbook is None
    assert ir.package_id == "pkg_" + ir.semantic_sha256[:32]
    [doc] = ir.texts

    index = DocumentIndex(ir)
    span_p1 = index.resolve_quote("filing.pdf", "Revenue reached $1,234.50")
    span_p2 = index.resolve_quote("filing.pdf", "Prepared by Example LLP")
    assert span_p1 is not None
    assert span_p1.page == 1
    assert span_p2 is not None
    assert span_p2.page == 2
    assert doc.text[span_p1.start : span_p1.end] == "Revenue reached $1,234.50"
    assert doc.text[span_p2.start : span_p2.end] == "Prepared by Example LLP"

    assert verify_leaf(Decimal("1234.50"), ["Revenue reached $1,234.50"], doc)
    assert verify_leaf("Example LLP", ["Prepared by Example LLP"], doc)
    assert verify_leaf(2025, ["in fiscal 2025"], doc)
    assert not verify_leaf(Decimal("9999.00"), ["Revenue reached $1,234.50"], doc)
    assert not verify_leaf("Other LLP", ["Prepared by Example LLP"], doc)
    assert verify_leaf(True, [], doc)
    assert verify_leaf(None, [], doc)


def test_ingest_pdf_raises_clean_error_when_external_extra_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "pypdf", None)
    with pytest.raises(PdfExtraError, match="external"):
        ingest_pdf("doc.pdf", b"%PDF-1.4\n")


def test_external_hygiene_rejects_tracked_files_under_external_dirs(tmp_path: Path) -> None:
    from tests.git_support import Repo
    from tools.check_external_hygiene import main as hygiene_main
    from tools.check_external_hygiene import tracked_external_files

    repo = Repo(tmp_path)
    repo.commit("seed")
    assert tracked_external_files(repo.root) == []
    assert hygiene_main(["--root", str(repo.root)]) == 0

    repo.write("data/external/extractbench/sample.pdf", "fake")
    repo.commit("track external")
    assert tracked_external_files(repo.root) == ["data/external/extractbench/sample.pdf"]
    assert hygiene_main(["--root", str(repo.root)]) == 1
