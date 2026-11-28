"""The pinned semantic-hash projection (SPEC §4.4, AC #6)."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from doc_extract_eval.domain.canonical import sha256_hex
from doc_extract_eval.domain.models import (
    CellIR,
    DocumentIR,
    IngestionFinding,
    RowIR,
    SheetIR,
    TextDocIR,
    WorkbookIR,
)
from doc_extract_eval.domain.semantic import (
    BUILTIN_FORMAT_CODES,
    build_document_ir,
    resolve_format_code,
    semantic_sha256,
)
from doc_extract_eval.domain.text import segment_sentences
from tests.strategies import decimals, lexical_forms, text_docs, text_sets, workbooks


def package(workbook: WorkbookIR, texts: tuple[TextDocIR, ...]) -> DocumentIR:
    return build_document_ir("pkg", workbook, texts)


def map_sheets(workbook: WorkbookIR, change: Callable[[SheetIR], dict[str, Any]]) -> WorkbookIR:
    sheets = tuple(sheet.model_copy(update=change(sheet)) for sheet in workbook.sheets)
    return workbook.model_copy(update={"sheets": sheets})


def map_cells(workbook: WorkbookIR, change: Callable[[CellIR], dict[str, Any]]) -> WorkbookIR:
    def rows(sheet: SheetIR) -> dict[str, Any]:
        return {
            "rows": tuple(
                row.model_copy(
                    update={"cells": tuple(c.model_copy(update=change(c)) for c in row.cells)}
                )
                for row in sheet.rows
            )
        }

    return map_sheets(workbook, rows)


@given(workbooks(), text_sets(), st.text(max_size=8), st.integers(0, 400), st.data())
def test_excluded_fields_never_change_the_hash(
    workbook: WorkbookIR, texts: tuple[TextDocIR, ...], label: str, num: int, data: st.DataObject
) -> None:
    ir = package(workbook, texts)
    expected = semantic_sha256(ir)
    assert ir.semantic_sha256 == expected

    relabelled = ir.model_copy(update={"package_id": label, "semantic_sha256": "0" * 64})
    assert semantic_sha256(relabelled) == expected

    variants = [
        map_cells(workbook, lambda _: {"num_fmt_id": num}),
        map_sheets(
            workbook,
            lambda _: {
                "declared_dimension": data.draw(st.none() | st.just("A1:XFD1048576")),
                "observed_extent": data.draw(st.none() | st.just("B2:C3")),
                "styled_empty_cells": data.draw(st.integers(0, 10**6)),
            },
        ),
        workbook.model_copy(update={"byte_sha256": sha256_hex(label.encode())}),
    ]
    for variant in variants:
        assert semantic_sha256(package(variant, texts)) == expected

    resegmented = tuple(
        text.model_copy(update={"sentences": (), "byte_sha256": sha256_hex(b"other")})
        for text in texts
    )
    finding = IngestionFinding(kind="hidden_rows", doc_id="quote.xlsx", sheet="x", rows=(3,))
    assert semantic_sha256(build_document_ir("pkg", workbook, resegmented, [finding])) == expected


@given(workbooks(), text_sets(), st.randoms(use_true_random=False))
def test_text_upload_order_never_changes_the_hash(
    workbook: WorkbookIR, texts: tuple[TextDocIR, ...], rng: Any
) -> None:
    shuffled = list(texts)
    rng.shuffle(shuffled)
    unordered = DocumentIR(
        package_id="pkg",
        workbook=workbook,
        texts=tuple(shuffled),
        findings=(),
        semantic_sha256="0" * 64,
    )
    assert semantic_sha256(unordered) == package(workbook, texts).semantic_sha256


@given(workbooks(), text_docs("addendum-1.txt"))
def test_renaming_a_document_changes_the_hash(workbook: WorkbookIR, text: TextDocIR) -> None:
    renamed_text = text.model_copy(
        update={
            "doc_id": "addendum-9.txt",
            "sentences": segment_sentences("addendum-9.txt", text.text),
        }
    )
    renamed_workbook = workbook.model_copy(update={"doc_id": "quote-v2.xlsx"})
    base = package(workbook, (text,)).semantic_sha256
    assert package(workbook, (renamed_text,)).semantic_sha256 != base
    assert package(renamed_workbook, (text,)).semantic_sha256 != base


def single_cell_hash(kind: str, lexical: str, **extra: Any) -> str:
    fields: dict[str, Any] = {
        "ref": "C4", "row": 4, "col": 3, "kind": kind, "lexical": lexical, "formula": None,
        "formula_state": "none", "num_fmt_id": 0, "format_code": "General", "comment": None,
    }  # fmt: skip
    fields.update(extra)
    sheet = SheetIR(
        name="Quote", position=0, state="visible", declared_dimension=None, observed_extent=None,
        merged_ranges=(), rows=(RowIR(index=4, hidden=False, cells=(CellIR(**fields),)),),
        styled_empty_cells=0,
    )  # fmt: skip
    workbook = WorkbookIR(doc_id="q.xlsx", date1904=False, sheets=(sheet,), byte_sha256="a" * 64)
    return package(workbook, ()).semantic_sha256


@given(decimals.flatmap(lambda d: st.tuples(lexical_forms(d), lexical_forms(d))))
def test_numeric_lexicals_hash_by_normalized_value(spellings: tuple[str, str]) -> None:
    first, second = spellings
    assert single_cell_hash("number", first) == single_cell_hash("number", second)


@given(decimals, decimals)
def test_different_numbers_hash_differently(a: Decimal, b: Decimal) -> None:
    if a != b:
        assert single_cell_hash("number", str(a)) != single_cell_hash("number", str(b))


def test_numeric_lexical_uses_normalize_positional_rendering() -> None:
    assert single_cell_hash("number", "1.50") == single_cell_hash("number", "15E-1")
    assert single_cell_hash("number", "100") == single_cell_hash("number", "1E+2")
    assert single_cell_hash("number", "0.0") == single_cell_hash("number", "-0")
    assert single_cell_hash("number", "1.5") != single_cell_hash("text", "1.5")


def test_booleans_canonicalize_to_true_and_false() -> None:
    assert single_cell_hash("bool", "1") == single_cell_hash("bool", "TRUE")
    assert single_cell_hash("bool", "0") == single_cell_hash("bool", "FALSE")
    assert single_cell_hash("bool", "1") != single_cell_hash("bool", "0")


def test_text_and_errors_hash_verbatim() -> None:
    assert single_cell_hash("text", "1.50") != single_cell_hash("text", "1.5")
    assert single_cell_hash("text", "EA") != single_cell_hash("text", "ea")
    assert single_cell_hash("error", "#N/A") != single_cell_hash("error", "#VALUE!")


def test_uncached_formulas_hash_a_null_lexical() -> None:
    uncached = single_cell_hash("number", None, formula="D4*E4", formula_state="uncached")  # type: ignore[arg-type]
    cached = single_cell_hash("number", "184.5", formula="D4*E4", formula_state="cached")
    assert uncached != cached


def test_included_fields_change_the_hash() -> None:
    base = single_cell_hash("text", "Bolt")
    assert single_cell_hash("text", "Bolt", comment="note") != base
    assert single_cell_hash("text", "Bolt", format_code="@") != base
    assert single_cell_hash("text", "Bolt", formula="A1", formula_state="cached") != base


def test_merged_ranges_order_and_case_are_canonical() -> None:
    def merged_hash(ranges: tuple[str, ...]) -> str:
        sheet = SheetIR(
            name="Quote", position=0, state="visible", declared_dimension=None,
            observed_extent=None, merged_ranges=ranges, rows=(), styled_empty_cells=0,
        )  # fmt: skip
        wb = WorkbookIR(doc_id="q.xlsx", date1904=False, sheets=(sheet,), byte_sha256="a" * 64)
        return package(wb, ()).semantic_sha256

    assert merged_hash(("C3:D4", "A1:B1")) == merged_hash(("A1:B1", "D4:C3"))
    assert merged_hash(("A1:B1",)) != merged_hash(("A1:C1",))


def test_format_codes_resolve_custom_first_then_builtin_table() -> None:
    assert resolve_format_code(0, {}) == "General"
    assert resolve_format_code(4, {}) == "#,##0.00"
    assert resolve_format_code(4, {4: "0.000"}) == "0.000"
    assert resolve_format_code(164, {164: '"$"#,##0.00'}) == '"$"#,##0.00'
    assert resolve_format_code(164, {}) is None
    assert resolve_format_code(7, {}) is None  # built-in ID without a listed code
    assert resolve_format_code(None, {}) is None
    assert set(BUILTIN_FORMAT_CODES) == {
        *range(0, 5),
        *range(9, 23),
        *range(37, 41),
        *range(45, 50),
    }
