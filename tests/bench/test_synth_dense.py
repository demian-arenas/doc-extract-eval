"""Large value-dense perf sheets (SPEC §6.1 `perf`); opt-in: `uv run pytest -m bench`."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from evals.synth.perf import DENSE_SIZES, write_dense

pytestmark = pytest.mark.bench


@pytest.mark.parametrize("key", ["1m", "10m"])
def test_dense_sheets_hold_exactly_their_cell_count(tmp_path: Path, key: str) -> None:
    path = tmp_path / f"dense-{key}.xlsx"
    size = write_dense(path, DENSE_SIZES[key])
    archive = zipfile.ZipFile(path)
    assert archive.getinfo("xl/worksheets/sheet1.xml").file_size == size
    cells, carry = 0, b""
    with archive.open("xl/worksheets/sheet1.xml") as sheet:
        while chunk := sheet.read(1 << 20):
            data = carry + chunk
            cells += data.count(b"<c ")
            carry = data[-2:]  # too short to hold a whole match, long enough to bridge one
    assert cells == DENSE_SIZES[key]
