"""A1 cell-reference helpers shared by the IR, the semantic hash, and the generator."""

from __future__ import annotations

import re

MAX_COLUMN = 16_384  # XFD
MAX_ROW = 1_048_576

_CELL = re.compile(r"^\$?([A-Za-z]{1,3})\$?([1-9][0-9]{0,6})$")


def column_letters(col: int) -> str:
    """1-based column index → letters (1 → ``A``, 27 → ``AA``)."""
    if not 1 <= col <= MAX_COLUMN:
        raise ValueError(f"column out of range: {col}")
    letters = ""
    while col:
        col, rem = divmod(col - 1, 26)
        letters = chr(ord("A") + rem) + letters
    return letters


def column_index(letters: str) -> int:
    """Column letters (any case) → 1-based index."""
    if not letters.isalpha() or not letters.isascii():
        raise ValueError(f"not column letters: {letters!r}")
    col = 0
    for char in letters.upper():
        col = col * 26 + (ord(char) - ord("A") + 1)
    if col > MAX_COLUMN:
        raise ValueError(f"column out of range: {letters!r}")
    return col


def cell_ref(row: int, col: int) -> str:
    if not 1 <= row <= MAX_ROW:
        raise ValueError(f"row out of range: {row}")
    return f"{column_letters(col)}{row}"


def parse_cell(ref: str) -> tuple[int, int]:
    """``"F12"`` → ``(12, 6)`` as (row, column)."""
    match = _CELL.match(ref)
    if match is None:
        raise ValueError(f"not an A1 cell reference: {ref!r}")
    row = int(match.group(2))
    if row > MAX_ROW:
        raise ValueError(f"row out of range: {ref!r}")
    return row, column_index(match.group(1))


def parse_range(ref: str) -> tuple[int, int, int, int]:
    """``"B11:C12"`` → (first row, first column, last row, last column), corners normalized."""
    first, sep, last = ref.partition(":")
    r1, c1 = parse_cell(first)
    r2, c2 = parse_cell(last) if sep else (r1, c1)
    return min(r1, r2), min(c1, c2), max(r1, r2), max(c1, c2)


def range_ref(first_row: int, first_col: int, last_row: int, last_col: int) -> str:
    """Render a range as uppercase ``A1:B2``."""
    return f"{cell_ref(first_row, first_col)}:{cell_ref(last_row, last_col)}"
