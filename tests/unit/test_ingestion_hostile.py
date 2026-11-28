"""Hostile inputs and the typed error taxonomy (SPEC §3, §4.1; AC #4).

Every T02 hostile fixture must raise its labelled code and HTTP status within
its bound, every error class must be reachable, and no mutated input may raise
anything but an `IngestionError`.
"""

from __future__ import annotations

import contextlib
import io
import time
import zipfile
from collections.abc import Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st

from doc_extract_eval.ingestion import (
    ERRORS,
    CellLimitError,
    CompressionRatioError,
    CorruptZipError,
    DecompressedLimitError,
    DocumentLimitError,
    ForbiddenDTDError,
    IngestionError,
    IngestionLimits,
    LegacyOrEncryptedError,
    MalformedPackageError,
    MalformedXMLError,
    MemberLimitError,
    MissingPartError,
    SheetLimitError,
    TextDecodeError,
    UnsupportedWorkbookError,
    count_workbook_cells,
)
from evals.synth.hostile import CASES, HostileCase
from evals.synth.xlsx import XML_DECL
from tests.ooxml_support import Sheet, ingest, one_sheet, patch_member, rels, worksheet, xlsx

SHEET = "xl/worksheets/sheet1.xml"
ROWS = '<row r="1"><c r="A1"><v>1</v></c><c r="B1" t="s"><v>0</v></c></row>'
BOUND_S = {"zip_bomb_honest_header": 1.0, "declared_size_bomb": 1.0}


def valid() -> bytes:
    return one_sheet(ROWS, strings=["bolt"])


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
def test_every_hostile_fixture_raises_its_labelled_error(case: HostileCase) -> None:
    data = case.build()
    limits = IngestionLimits(**case.limits_override)  # type: ignore[arg-type]
    start = time.perf_counter()
    with pytest.raises(IngestionError) as raised:
        ingest(data, limits, case.filename)
    elapsed = time.perf_counter() - start
    assert (raised.value.code, raised.value.http_status) == (case.expected_code, case.http_status)
    assert elapsed < BOUND_S.get(case.name, 30.0)


def test_bombs_trip_where_their_labels_say() -> None:
    by_name = {case.name: case for case in CASES}

    def detail(name: str) -> dict[str, str | int | None]:
        with pytest.raises(IngestionError) as raised:
            ingest(by_name[name].build())
        return raised.value.detail

    assert "compressed_bytes" in detail("zip_bomb_honest_header")  # preflight ratio
    assert "declared_bytes" in detail("declared_size_bomb")  # preflight declared size
    assert "inflated_bytes" in detail("lying_header_bomb")  # the streaming counter
    assert detail("size_lie_below_caps")["reason"] == "size_mismatch"


def test_errors_carry_codes_statuses_and_no_document_content() -> None:
    assert len({error.code for error in ERRORS}) == len(ERRORS)
    assert {error.http_status for error in ERRORS} == {413, 415, 422}
    hidden_text = "confidential-cell-text"
    with pytest.raises(MalformedXMLError) as raised:
        ingest(one_sheet(f'<row r="1"><c r="A1"><v>{hidden_text}</v></c></row>'))
    assert hidden_text not in str(raised.value)
    assert hidden_text not in repr(raised.value.detail)


# --- Every class is reachable ------------------------------------------------------------


def rezip(data: bytes, transform: Callable[[str, bytes], bytes | None]) -> bytes:
    """Rewrite each member through ``transform``; None drops it."""
    source = zipfile.ZipFile(io.BytesIO(data))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as out:
        for info in source.infolist():
            changed = transform(info.filename, source.read(info))
            if changed is not None:
                out.writestr(info.filename, changed)
    return buffer.getvalue()


def bzip2_sheet() -> bytes:
    source = zipfile.ZipFile(io.BytesIO(valid()))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as out:
        for info in source.infolist():
            method = zipfile.ZIP_BZIP2 if info.filename == SHEET else zipfile.ZIP_DEFLATED
            out.writestr(info.filename, source.read(info), compress_type=method)
    return buffer.getvalue()


def duplicate_member() -> bytes:
    buffer = io.BytesIO(valid())
    with zipfile.ZipFile(buffer, "a") as out:
        out.writestr("XL/Workbook.xml", b"<workbook/>")
    return buffer.getvalue()


def dtd_in(part: str, prolog: bytes) -> bytes:
    return rezip(
        valid(), lambda name, data: prolog + data.split(b"?>", 1)[1] if name == part else data
    )


DOCX_MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
WORKBOOK_RELS = "xl/_rels/workbook.xml.rels"
BOM_COMMENT_DTD = b'\xef\xbb\xbf<?xml version="1.0"?>\n<!-- c --><!DOCTYPE x [<!ENTITY e "y">]>'


def with_parts(parts: dict[str, str | bytes | None]) -> Callable[[], bytes]:
    """A builder for the valid workbook with some parts replaced or (None) removed."""
    return lambda: one_sheet(ROWS, strings=["bolt"], parts=parts)


def external_sheet() -> bytes:
    target = rels(("rId1", "worksheet", "https://example.invalid/s.xml"), external=["rId1"])
    return one_sheet(ROWS, parts={WORKBOOK_RELS: target})


def macro_sheet() -> bytes:
    return one_sheet(
        ROWS, parts={WORKBOOK_RELS: rels(("rId1", "xlMacrosheet", "worksheets/sheet1.xml"))}
    )


def sheets(*names: str) -> Callable[[], bytes]:
    return lambda: xlsx([Sheet(name, worksheet(ROWS)) for name in names])


Builder = Callable[[], bytes]
REACHABLE: list[tuple[str, type[IngestionError], Builder, dict[str, int]]] = [
    ("encrypted", LegacyOrEncryptedError, lambda: patch_member(valid(), SHEET, "flags", 1), {}),
    ("bzip2", UnsupportedWorkbookError, bzip2_sheet, {}),
    ("docx", UnsupportedWorkbookError, lambda: one_sheet(ROWS, main_content_type=DOCX_MAIN), {}),
    ("vba part", UnsupportedWorkbookError, with_parts({"xl/vbaProject.bin": b"x"}), {}),
    ("macro sheet", UnsupportedWorkbookError, macro_sheet, {}),
    ("crc lie", CorruptZipError, lambda: patch_member(valid(), SHEET, "crc", 0), {}),
    ("no end record", CorruptZipError, lambda: valid()[:-30], {}),
    ("no content types", MissingPartError, with_parts({"[Content_Types].xml": None}), {}),
    ("no root rels", MissingPartError, with_parts({"_rels/.rels": None}), {}),
    ("no sheet part", MissingPartError, with_parts({SHEET: None}), {}),
    ("duplicate member", MalformedPackageError, duplicate_member, {}),
    ("external sheet", MalformedPackageError, external_sheet, {}),
    (
        "no sheet rel",
        MalformedPackageError,
        lambda: one_sheet(ROWS, parts={WORKBOOK_RELS: rels()}),
        {},
    ),
    (
        "doctype",
        ForbiddenDTDError,
        lambda: dtd_in("[Content_Types].xml", b"<?xml?><!DOCTYPE T>"),
        {},
    ),
    ("bom comment doctype", ForbiddenDTDError, lambda: dtd_in(SHEET, BOM_COMMENT_DTD), {}),
    (
        "utf-16",
        MalformedXMLError,
        lambda: one_sheet(ROWS, parts={SHEET: worksheet(ROWS).encode("utf-16")}),
        {},
    ),
    (
        "shift_jis",
        MalformedXMLError,
        lambda: dtd_in(SHEET, b'<?xml version="1.0" encoding="shift_jis"?>'),
        {},
    ),
    (
        "not a worksheet",
        MalformedXMLError,
        lambda: one_sheet(ROWS, parts={SHEET: f"{XML_DECL}<chartsheet/>"}),
        {},
    ),
    ("duplicate sheet name", MalformedXMLError, sheets("Q", "q"), {}),
    ("workbook bytes", DocumentLimitError, valid, {"max_workbook_bytes": 100}),
    ("declared total", DecompressedLimitError, valid, {"max_declared_total_bytes": 1000}),
    ("inflated total", DecompressedLimitError, valid, {"max_inflated_total_bytes": 1000}),
    ("inflated part", DecompressedLimitError, valid, {"max_inflated_part_bytes": 200}),
    ("ratio", CompressionRatioError, valid, {"max_compression_ratio": 1}),
    ("cells", CellLimitError, valid, {"max_cells": 1}),
    (
        "shared strings",
        CellLimitError,
        lambda: one_sheet(ROWS, strings=["a", "b"]),
        {"max_cells": 1},
    ),
    ("sheets", SheetLimitError, sheets("A", "B"), {"max_sheets": 1}),
    ("members", MemberLimitError, valid, {"max_zip_members": 3}),
]


@pytest.mark.parametrize(
    ("error", "build", "limits"),
    [entry[1:] for entry in REACHABLE],
    ids=[entry[0] for entry in REACHABLE],
)
def test_every_error_class_is_reachable(
    error: type[IngestionError], build: Builder, limits: dict[str, int]
) -> None:
    with pytest.raises(error):
        ingest(build(), IngestionLimits(**limits))  # type: ignore[arg-type]


def test_every_error_class_is_exercised() -> None:
    labelled = {c.expected_code for c in CASES}
    covered = {entry[1] for entry in REACHABLE} | {e for e in ERRORS if e.code in labelled}
    assert set(ERRORS) - covered == {TextDecodeError}  # see test_ingestion_package.py


def test_counting_mode_enforces_the_same_bounds() -> None:
    lying = next(case for case in CASES if case.name == "lying_header_bomb")
    with pytest.raises(DecompressedLimitError):
        count_workbook_cells(lying.build(), IngestionLimits())
    with pytest.raises(CellLimitError):
        count_workbook_cells(valid(), IngestionLimits(max_cells=1))


# --- Mutations never escape the taxonomy --------------------------------------------------

BASE = xlsx(
    [
        Sheet(
            "Quote",
            worksheet(
                '<row r="1"><c r="A1" t="s" s="1"><v>0</v></c><c r="B1"><f>A1*2</f></c></row>'
                '<row r="2" hidden="1"><c r="A2" t="inlineStr"><is><t>x</t></is></c></row>',
                head='<dimension ref="A1:B2"/>',
                tail='<mergeCells count="1"><mergeCell ref="A1:B1"/></mergeCells>',
            ),
            comments={"A1": "note"},
        )
    ],
    styles='<cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="4"/></cellXfs>',
    strings=["bolt"],
)


def outcome(data: bytes) -> None:
    with contextlib.suppress(IngestionError):
        ingest(data)
    with contextlib.suppress(IngestionError):
        count_workbook_cells(data, IngestionLimits())


@given(st.integers(0, len(BASE)))
def test_truncated_archives_raise_only_typed_errors(cut: int) -> None:
    outcome(BASE[:cut])


@given(
    st.lists(st.tuples(st.integers(0, len(BASE) - 1), st.integers(0, 255)), min_size=1, max_size=8)
)
def test_byte_flips_raise_only_typed_errors(flips: list[tuple[int, int]]) -> None:
    data = bytearray(BASE)
    for at, value in flips:
        data[at] = value
    outcome(bytes(data))


PARTS = sorted(zipfile.ZipFile(io.BytesIO(BASE)).namelist())


@given(
    st.sampled_from(PARTS),
    st.integers(0, 10_000),
    st.integers(0, 64),
    st.binary(max_size=24)
    | st.sampled_from([b"<", b">", b"&", b"<!DOCTYPE x>", b'"', b"<c/>", b"\x00"]),
)
def test_xml_mutations_raise_only_typed_errors(
    part: str, at: int, drop: int, insert: bytes
) -> None:
    def mutate(name: str, data: bytes) -> bytes:
        if name != part:
            return data
        cut = at % (len(data) + 1)
        return data[:cut] + insert + data[cut + drop :]

    outcome(rezip(BASE, mutate))
