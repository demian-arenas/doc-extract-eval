"""On-demand hostile and perf inputs (SPEC §6.1): labels, structure, and size invariants."""

from __future__ import annotations

import io
import json
import re
import zipfile
import zlib
from pathlib import Path

import pytest

from evals.synth.hostile import CASES, CFB_MAGIC, SHEET_PART, write_hostile
from evals.synth.perf import LYING_DIMENSION, PADDING_FACTORS, padding_packages, write_perf
from evals.synth.xlsx import write_xlsx

MIB = 1 << 20
SPEC_ERRORS = {
    "ingestion.not_zip": 415,
    "ingestion.legacy_or_encrypted": 415,
    "ingestion.unsupported_workbook": 415,
    "ingestion.corrupt_zip": 422,
    "ingestion.malformed_package": 422,
    "ingestion.malformed_xml": 422,
    "ingestion.forbidden_dtd": 422,
    "ingestion.limit.decompressed": 413,
    "ingestion.limit.compression_ratio": 413,
    "ingestion.limit.cells": 413,
    "ingestion.limit.wall_clock": 413,
}
BUILT = {case.name: case.build() for case in CASES}


def sheet_member(data: bytes) -> zipfile.ZipInfo:
    return zipfile.ZipFile(io.BytesIO(data)).getinfo(SHEET_PART)


def inflate(data: bytes, info: zipfile.ZipInfo) -> int:
    """Bytes the raw deflate stream really produces, whatever the headers declare."""
    start = info.header_offset + 30 + len(info.filename.encode())
    stream = zlib.decompressobj(-15)
    total = 0
    for offset in range(start, start + info.compress_size, MIB):
        total += len(
            stream.decompress(data[offset : min(offset + MIB, start + info.compress_size)])
        )
    return total + len(stream.flush())


def test_every_spec_case_is_labelled_with_its_error_code() -> None:
    assert len(CASES) == 13
    assert {case.expected_code for case in CASES} == set(SPEC_ERRORS)
    assert all(SPEC_ERRORS[case.expected_code] == case.http_status for case in CASES)


def test_bombs_and_size_lies_have_the_headers_they_claim() -> None:
    honest = sheet_member(BUILT["zip_bomb_honest_header"])
    assert honest.file_size == 1 << 30
    assert honest.file_size / honest.compress_size > 200

    declared = sheet_member(BUILT["declared_size_bomb"])
    assert declared.file_size > 128 * MIB
    assert declared.file_size / declared.compress_size < 200
    assert inflate(BUILT["declared_size_bomb"], declared) == declared.file_size

    lying = sheet_member(BUILT["lying_header_bomb"])
    assert lying.file_size < MIB
    assert lying.file_size / lying.compress_size < 200
    assert inflate(BUILT["lying_header_bomb"], lying) > 128 * MIB

    lie = sheet_member(BUILT["size_lie_below_caps"])
    assert inflate(BUILT["size_lie_below_caps"], lie) == lie.file_size + 100


def test_malformed_and_unsupported_cases_carry_their_defect() -> None:
    assert BUILT["cfb_header"].startswith(CFB_MAGIC)
    assert not BUILT["not_zip"].startswith(b"PK")

    def part(case: str, name: str = SHEET_PART) -> bytes:
        return zipfile.ZipFile(io.BytesIO(BUILT[case])).read(name)

    assert not part("truncated_xml").endswith(b"</worksheet>")
    assert b"</rows>" in part("mismatched_tag")
    assert b"<!DOCTYPE" in part("billion_laughs")
    assert part("billion_laughs").count(b"<!ENTITY") == 10
    assert part("cell_count_bomb").count(b"<c ") == 1_000_001
    assert b"macroEnabled" in part("macro_enabled", "[Content_Types].xml")
    assert b'Target="../../outside/' in part("rels_outside_package", "xl/_rels/workbook.xml.rels")
    slow = next(case for case in CASES if case.name == "slow_parse_wall_clock")
    assert float(slow.limits_override["wall_clock_budget_s"]) < 0.01


def test_write_hostile_writes_the_files_and_their_labels(tmp_path: Path) -> None:
    labels = write_hostile(tmp_path, ["not_zip", "macro_enabled"])
    assert [label["name"] for label in labels] == ["not_zip", "macro_enabled"]
    assert json.loads((tmp_path / "cases.json").read_text()) == labels
    assert (tmp_path / "not-zip.xlsx").read_bytes() == BUILT["not_zip"]
    with pytest.raises(ValueError, match="unknown"):
        write_hostile(tmp_path, ["no_such_case"])


def test_padding_never_changes_the_semantic_hash_and_pads_as_specified() -> None:
    models = padding_packages()
    hashes = {model.document_ir(write_xlsx(model)).semantic_sha256 for model in models}
    assert len(hashes) == 1
    for factor, model in zip(PADDING_FACTORS, models, strict=True):
        archive = zipfile.ZipFile(io.BytesIO(write_xlsx(model)))
        styles = archive.read("xl/styles.xml").decode()
        xfs = int(re.search(r'<cellXfs count="(\d+)"', styles).group(1))  # type: ignore[union-attr]
        assert xfs >= 200 * factor
        sheets = [n for n in archive.namelist() if n.startswith("xl/worksheets/sheet")]
        for name in sheets:
            xml = archive.read(name).decode()
            assert xml.count('s="1"/>') == 2000 * factor
            assert f'<dimension ref="{LYING_DIMENSION}"/>' in xml
        joined = "".join(archive.read(n).decode() for n in sheets)
        assert 'hidden="1"' in joined
        assert re.search(r"<f>[^<]+</f><v>[^<]+</v>", joined), "a cached formula"
        assert re.search(r"<f>[^<]+</f>(?:<v></v>)?</c>", joined), "an uncached formula"
        assert any(n.startswith("xl/comments") for n in archive.namelist())
        assert b'state="hidden"' in archive.read("xl/workbook.xml")


def test_dense_sheet_streams_exactly_the_requested_cells(tmp_path: Path) -> None:
    labels = write_perf(tmp_path, ["100k"])
    dense = next(label for label in labels if label["name"] == "dense-100k")
    archive = zipfile.ZipFile(tmp_path / "dense-100k.xlsx")
    assert archive.testzip() is None
    xml = archive.read("xl/worksheets/sheet1.xml")
    assert xml.count(b"<c ") == dense["cells"] == 100_000
    assert len(xml) == dense["sheet_xml_bytes"]
