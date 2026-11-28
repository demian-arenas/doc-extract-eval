"""Performance inputs (SPEC §6.1 `perf`): padded packages and value-dense sheets.

Generated on demand into a gitignored directory and never committed. A padded
package is one fixed base package with ``2,000 * P`` styled empty cells per
sheet, ``200 * P`` unused ``cellXfs``, and a lying ``A1:XFD1048576`` dimension;
none of these enter the semantic hash, so every padding factor must ingest to
the base package's hash. Dense sheets are streamed so that even 10M cells never
sit in memory.
"""

from __future__ import annotations

import json
import zipfile
from collections.abc import Iterator, Sequence
from pathlib import Path
from xml.sax.saxutils import escape

from doc_extract_eval.domain.a1 import column_letters
from doc_extract_eval.domain.models import SheetIR

from .model import PackageModel, SheetDraft, make_workbook, sheet_draft
from .package import GeneratedPackage, PackageSpec, build_package
from .vocab import BENIGN_COMMENTS, PRODUCTS
from .xlsx import COMPRESS_LEVEL, NS_MAIN, XML_DECL, ZIP_DATE, workbook_parts, write_xlsx

PERF_SEED = "perf-v1"
PADDING_FACTORS = (1, 10, 100)
LYING_DIMENSION = "A1:XFD1048576"
DENSE_SIZES = {"100k": 100_000, "1m": 1_000_000, "10m": 10_000_000}
DENSE_WIDTH = 20
DEFAULT_DENSE = ("100k", "1m")


def padding_base() -> GeneratedPackage:
    """Dialect A, index 1: hidden rows, a hidden sheet, and cached and uncached formulas."""
    return build_package(PackageSpec("perf-base", "A", PERF_SEED, "scratch", 1))


def with_comment(sheet: SheetIR) -> SheetIR:
    """``sheet`` with a benign comment on its first uncommented text cell."""
    draft = sheet_draft(sheet)
    row, col = next(
        key
        for key, cell in sorted(draft.cells.items())
        if cell.kind == "text" and cell.comment is None
    )
    draft.comment(row, col, BENIGN_COMMENTS[0])
    return draft.freeze(sheet.position)


def padded(base: PackageModel, factor: int) -> PackageModel:
    sheets = list(base.workbook.sheets)
    if not any(c.comment for s in sheets for r in s.rows for c in r.cells):
        sheets[0] = with_comment(sheets[0])
    sheets = [
        s.model_copy(
            update={"styled_empty_cells": 2000 * factor, "declared_dimension": LYING_DIMENSION}
        )
        for s in sheets
    ]
    workbook = base.workbook.model_copy(update={"sheets": tuple(sheets)})
    return base.replace(
        package_id=f"perf-padding-{factor}x", workbook=workbook, extra_xfs=200 * factor
    )


def padding_packages(factors: Sequence[int] = PADDING_FACTORS) -> list[PackageModel]:
    base = padding_base().model
    return [padded(base, factor) for factor in factors]


DENSE_STRINGS = tuple(f"{p.noun} type {n}" for n, p in enumerate(PRODUCTS[:50], start=1))


def dense_rows(cells: int, width: int = DENSE_WIDTH) -> Iterator[str]:
    """Row XML for ``cells`` values: a shared string in column A, numbers elsewhere."""
    letters = [column_letters(c) for c in range(1, width + 1)]
    strings = len(DENSE_STRINGS)
    for r in range(1, -(-cells // width) + 1):
        n = min(width, cells - (r - 1) * width)
        body = [f'<c r="A{r}" t="s"><v>{r % strings}</v></c>']
        body += [
            f'<c r="{letters[c]}{r}"><v>{(r * 7 + c * 13) % 100_003}.{c * 7 % 100:02d}</v></c>'
            for c in range(1, n)
        ]
        yield f'<row r="{r}">{"".join(body)}</row>'


def dense_parts() -> list[tuple[str, bytes]]:
    """Every part of a one-sheet workbook except the sheet, which is streamed."""
    skeleton = make_workbook("dense.xlsx", [SheetDraft(name="Values")])
    strings = "".join(f"<si><t>{escape(s)}</t></si>" for s in DENSE_STRINGS)
    shared = (
        f'{XML_DECL}<sst xmlns="{NS_MAIN}" count="{len(DENSE_STRINGS)}" '
        f'uniqueCount="{len(DENSE_STRINGS)}">{strings}</sst>'
    ).encode()
    parts = workbook_parts(skeleton)
    return [
        (name, shared if name == "xl/sharedStrings.xml" else data)
        for name, data in parts
        if name != "xl/worksheets/sheet1.xml"
    ]


def write_dense(path: Path, cells: int) -> int:
    """Stream a dense workbook to ``path``; return the inflated sheet size in bytes."""
    rows = -(-cells // DENSE_WIDTH)
    dimension = f"A1:{column_letters(DENSE_WIDTH if rows > 1 else cells)}{rows}"
    head = f'{XML_DECL}<worksheet xmlns="{NS_MAIN}"><dimension ref="{dimension}"/><sheetData>'
    size = 0

    def info(name: str) -> zipfile.ZipInfo:
        zinfo = zipfile.ZipInfo(name, date_time=ZIP_DATE)
        zinfo.create_system = 3
        zinfo.external_attr = 0o644 << 16
        zinfo.compress_type = zipfile.ZIP_DEFLATED
        return zinfo

    with zipfile.ZipFile(path, "w", compresslevel=COMPRESS_LEVEL) as archive:
        for name, data in dense_parts():
            archive.writestr(info(name), data, compresslevel=COMPRESS_LEVEL)
        with archive.open(info("xl/worksheets/sheet1.xml"), "w", force_zip64=True) as sheet:
            chunk: list[str] = [head]
            for row in dense_rows(cells):
                chunk.append(row)
                if len(chunk) >= 1024:
                    data = "".join(chunk).encode()
                    sheet.write(data)
                    size += len(data)
                    chunk = []
            chunk.append("</sheetData></worksheet>")
            data = "".join(chunk).encode()
            sheet.write(data)
            size += len(data)
    return size


def write_perf(out: Path, dense: Sequence[str] = DEFAULT_DENSE) -> list[dict[str, object]]:
    """Write the padded packages and the chosen dense sheets plus ``cases.json``."""
    unknown = set(dense) - set(DENSE_SIZES)
    if unknown:
        raise ValueError(f"unknown dense sizes: {sorted(unknown)}; choose from {list(DENSE_SIZES)}")
    out.mkdir(parents=True, exist_ok=True)
    labels: list[dict[str, object]] = []
    for factor, model in zip(PADDING_FACTORS, padding_packages(), strict=True):
        folder = out / model.package_id
        folder.mkdir(exist_ok=True)
        xlsx = write_xlsx(model)
        (folder / model.workbook.doc_id).write_bytes(xlsx)
        for name, data in model.text_bytes().items():
            (folder / name).write_bytes(data)
        labels.append(
            {
                "name": model.package_id,
                "kind": "padding",
                "factor": factor,
                "styled_empty_cells_per_sheet": 2000 * factor,
                "extra_cell_xfs": 200 * factor,
                "declared_dimension": LYING_DIMENSION,
                "semantic_sha256": model.document_ir(xlsx).semantic_sha256,
                "bytes": len(xlsx),
            }
        )
    for key in dense:
        cells = DENSE_SIZES[key]
        path = out / f"dense-{key}.xlsx"
        sheet_bytes = write_dense(path, cells)
        labels.append(
            {
                "name": f"dense-{key}",
                "kind": "dense",
                "cells": cells,
                "rows": -(-cells // DENSE_WIDTH),
                "sheet_xml_bytes": sheet_bytes,
                "bytes": path.stat().st_size,
                "needs_raised_limits": cells > 1_000_000 or sheet_bytes > 128 * (1 << 20),
            }
        )
    (out / "cases.json").write_text(json.dumps(labels, indent=2, sort_keys=True) + "\n")
    return labels
