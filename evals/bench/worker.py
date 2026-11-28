"""One benchmark trial: ``python -I worker.py IMPLEMENTATION MODE PATH LIMITS_JSON``.

It runs as a script in a fresh isolated interpreter and imports only the
standard library, ``doc_extract_eval``, and the library under test, so the
parent's ``os.wait4`` peak RSS belongs to this one trial. It prints one JSON
object: the non-empty cells counted, the work time in nanoseconds (open plus
full iteration over every sheet, hidden ones included, after all imports), and
its own peak RSS after imports and before the work.

``MODE`` applies to the scanner only: ``ingest`` builds the full `DocumentIR`
with `ingest_package`, ``count`` runs `count_workbook_cells`. The libraries are
loaded with ``importlib`` because they are installed only with the ``bench``
dependency group.
"""

from __future__ import annotations

import importlib
import json
import resource
import sys
import time
from collections.abc import Callable
from pathlib import Path

RSS_UNIT = 1 if sys.platform == "darwin" else 1024

Run = Callable[[Path], int]


def scanner(mode: str, limits_json: str) -> Run:
    from doc_extract_eval.ingestion import (
        IngestionLimits,
        InputFile,
        count_workbook_cells,
        ingest_package,
    )

    limits = IngestionLimits.model_validate_json(limits_json)

    def run(path: Path) -> int:
        with path.open("rb") as source:
            if mode == "count":
                return count_workbook_cells(source, limits).cells
            ir = ingest_package([InputFile(path.name, source)], limits)
        assert ir.workbook is not None
        return sum(len(row.cells) for sheet in ir.workbook.sheets for row in sheet.rows)

    return run


def calamine(mode: str, limits_json: str) -> Run:
    workbook_type = importlib.import_module("python_calamine").CalamineWorkbook

    def run(path: Path) -> int:
        workbook = workbook_type.from_path(str(path))
        return sum(
            value != ""
            for name in workbook.sheet_names
            for row in workbook.get_sheet_by_name(name).to_python()
            for value in row
        )

    return run


def openpyxl(read_only: bool, reset_dimensions: bool) -> Callable[[str, str], Run]:
    def load(mode: str, limits_json: str) -> Run:
        load_workbook = importlib.import_module("openpyxl").load_workbook

        def run(path: Path) -> int:
            workbook = load_workbook(path, read_only=read_only)
            cells = 0
            for sheet in workbook.worksheets:
                if reset_dimensions:
                    sheet.reset_dimensions()
                for row in sheet.iter_rows(values_only=True):
                    cells += sum(value is not None for value in row)
            workbook.close()
            return cells

        return run

    return load


LOADERS: dict[str, Callable[[str, str], Run]] = {
    "scanner": scanner,
    "python-calamine": calamine,
    "openpyxl-ro": openpyxl(read_only=True, reset_dimensions=False),
    "openpyxl-ro-reset": openpyxl(read_only=True, reset_dimensions=True),
    "openpyxl-full": openpyxl(read_only=False, reset_dimensions=False),
}


def main(argv: list[str]) -> int:
    implementation, mode, path, limits_json = argv
    run = LOADERS[implementation](mode, limits_json)
    base = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * RSS_UNIT
    start = time.perf_counter_ns()
    cells = run(Path(path))
    work_ns = time.perf_counter_ns() - start
    print(json.dumps({"cells": cells, "work_ns": work_ns, "base_rss_bytes": base}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
