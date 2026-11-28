"""Header mapping (SPEC §5.2): dictionary plus fuzzy matching, stacked headers, type profiles.

A header row is the first visible row with at least three cells that match a
role of the header dictionary (``difflib`` ratio ≥ 0.85 over normalized text)
and that cover two of the required roles. Up to three contiguous header rows
stack, and merged ranges propagate their text across the header block. A
column takes its role from its lowest own header text that matches, so a
group header such as ``Price`` over ``Unit price | Price unit | Total`` never
overrides the specific labels below it. Column type profiles break ties
between roles of equal score and reject roles the column's cells contradict.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from difflib import SequenceMatcher
from fractions import Fraction
from functools import cache

from doc_extract_eval.domain import lexicon as nz
from doc_extract_eval.domain.a1 import parse_range
from doc_extract_eval.domain.models import CellIR, RowIR, SheetIR

from .vocabulary import (
    EXPLICIT_UNANSWERABLE,
    FUZZY_FLOOR,
    HEADER_SYNONYMS,
    MAX_HEADER_ROWS,
    REQUIRED_ROLES,
    ROLES,
    Role,
)

CONFIDENCE_QUANTUM = Decimal("0.001")
_FLOOR = Fraction(FUZZY_FLOOR)
_HEADER_CHARS = re.compile(r"[^0-9a-z#/]+")


def normalize_header(text: str) -> str:
    """NFKC, casefold, punctuation to spaces (``Lead time (days)`` → ``lead time days``)."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(_HEADER_CHARS.sub(" ", folded).split())


def ratio(a: str, b: str) -> Fraction:
    """`difflib.SequenceMatcher` ratio, computed exactly (2·matches / total length)."""
    if not a and not b:
        return Fraction(1)
    blocks = SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
    return Fraction(2 * sum(block.size for block in blocks), len(a) + len(b))


@cache
def role_scores(text: str) -> Mapping[Role, Fraction]:
    """Best synonym ratio per role, keeping only the roles at or above the fuzzy floor."""
    normalized = normalize_header(text)
    if not normalized:
        return {}
    scores: dict[Role, Fraction] = {}
    for role in ROLES:
        best = max(ratio(normalized, synonym) for synonym in HEADER_SYNONYMS[role])
        if best >= _FLOOR:
            scores[role] = best
    return scores


def quantize_confidence(value: Fraction) -> Decimal:
    return (Decimal(value.numerator) / Decimal(value.denominator)).quantize(
        CONFIDENCE_QUANTUM, rounding=ROUND_HALF_UP
    )


@dataclass(frozen=True)
class Table:
    """The header mapping of one visible sheet."""

    sheet: SheetIR
    header_rows: tuple[int, ...]  # empty when the sheet has no header candidate
    columns: Mapping[Role, int]  # role -> 1-based column
    scores: Mapping[Role, Fraction]
    header_confidence: Decimal
    detected: bool

    @property
    def multirow(self) -> bool:
        return len(self.header_rows) > 1

    @property
    def last_header_row(self) -> int:
        return self.header_rows[-1] if self.header_rows else 0

    def data_rows(self) -> tuple[RowIR, ...]:
        """Visible rows below the header block (all visible rows without a header)."""
        return tuple(
            row for row in self.sheet.rows if not row.hidden and row.index > self.last_header_row
        )

    def cell(self, row: RowIR, role: Role) -> CellIR | None:
        col = self.columns.get(role)
        if col is None:
            return None
        return next((cell for cell in row.cells if cell.col == col), None)


def _text(cell: CellIR) -> str | None:
    if cell.kind != "text" or cell.lexical is None or not cell.lexical.strip():
        return None
    return cell.lexical


def _matching_cells(row: RowIR) -> dict[int, Mapping[Role, Fraction]]:
    found: dict[int, Mapping[Role, Fraction]] = {}
    for cell in row.cells:
        text = _text(cell)
        if text is not None and (scores := role_scores(text)):
            found[cell.col] = scores
    return found


def _is_header_row(row: RowIR) -> bool:
    matches = _matching_cells(row)
    covered = {role for scores in matches.values() for role in scores}
    return len(matches) >= 3 and len(covered & set(REQUIRED_ROLES)) >= 2


def _is_stack_row(row: RowIR) -> bool:
    """A row that continues a header block: every cell is header text with a role match."""
    return bool(row.cells) and all(
        _text(cell) is not None and role_scores(cell.lexical or "") for cell in row.cells
    )


def _header_block(sheet: SheetIR) -> tuple[RowIR, ...]:
    visible = [row for row in sheet.rows if not row.hidden]
    for position, row in enumerate(visible):
        if not _is_header_row(row):
            continue
        block = [row]
        above = position - 1
        while (
            len(block) < MAX_HEADER_ROWS
            and above >= 0
            and visible[above].index == block[0].index - 1
            and _is_stack_row(visible[above])
        ):
            block.insert(0, visible[above])
            above -= 1
        below = position + 1
        while (
            len(block) < MAX_HEADER_ROWS
            and below < len(visible)
            and visible[below].index == block[-1].index + 1
            and _is_stack_row(visible[below])
        ):
            block.append(visible[below])
            below += 1
        return tuple(block)
    return ()


def _column_texts(sheet: SheetIR, block: Sequence[RowIR]) -> dict[int, list[str]]:
    """Per column, its candidate header texts in priority order.

    Own texts come first, lowest row first; then texts propagated from merged
    ranges; then the top-down concatenation of every stacked text.
    """
    rows = {row.index for row in block}
    own: dict[int, list[tuple[int, str]]] = {}
    for row in block:
        for cell in row.cells:
            text = _text(cell)
            if text is not None:
                own.setdefault(cell.col, []).append((row.index, text))
    propagated: dict[int, list[tuple[int, str]]] = {}
    texts_at = {
        (row.index, cell.col): text
        for row in block
        for cell in row.cells
        if (text := _text(cell)) is not None
    }
    for merged in sheet.merged_ranges:
        top, left, bottom, right = parse_range(merged)
        if not any(top <= index <= bottom for index in rows):
            continue
        source = texts_at.get((top, left))
        if source is None:
            continue
        for col in range(left, right + 1):
            if col != left or bottom > top:
                propagated.setdefault(col, []).append((top, source))
    candidates: dict[int, list[str]] = {}
    for col in sorted({*own, *propagated}):
        mine = sorted(own.get(col, []), key=lambda item: -item[0])
        inherited = sorted(propagated.get(col, []), key=lambda item: -item[0])
        stacked = sorted([*mine, *inherited], key=lambda item: item[0])
        ordered = [text for _, text in mine] + [text for _, text in inherited]
        if len(stacked) > 1:
            ordered.append(" ".join(text for _, text in stacked))
        candidates[col] = ordered
    return candidates


# --- Column type profiles ------------------------------------------------------------------------


@dataclass(frozen=True)
class Profile:
    """Shares of a column's data cells that read as each value type."""

    cells: int
    numeric: int
    integer: int
    money: int
    sku_like: int
    wordy: int
    neutral: int  # explicit-unanswerable or number-free text ("as required")

    def share(self, count: int, *, with_neutral: bool = False) -> Fraction:
        total = self.cells
        hits = count + (self.neutral if with_neutral else 0)
        return Fraction(0) if total == 0 else Fraction(hits, total)


_WORD = re.compile(r"[^\W\d_]{2,}")


def _profile(cells: Iterable[CellIR], separator: nz.DecimalSeparator) -> Profile:
    counts = dict(cells=0, numeric=0, integer=0, money=0, sku_like=0, wordy=0, neutral=0)
    for cell in cells:
        if cell.lexical is None or not cell.lexical.strip():
            continue
        counts["cells"] += 1
        text = nz.norm(cell.lexical)
        number = nz.read_number(cell.lexical, cell.kind, separator)
        if number is None and cell.kind == "text":
            number = nz.read_price(cell.lexical, cell.kind, separator) or nz.read_pack_count(
                cell.lexical
            )
        if number is not None:
            counts["numeric"] += 1
            currency = nz.read_currency(cell.lexical) or (
                nz.format_code_currency(cell.format_code) if cell.kind == "number" else None
            )
            if currency is None and number == number.to_integral_value():
                counts["integer"] += 1
            else:
                counts["money"] += 1
        elif text in EXPLICIT_UNANSWERABLE or not any(char.isdigit() for char in text):
            counts["neutral"] += 1
        if cell.kind == "text":
            if len(text.split()) == 1 and any(char.isdigit() for char in text) and len(text) <= 30:
                counts["sku_like"] += 1
            if len(_WORD.findall(text)) >= 2:
                counts["wordy"] += 1
    return Profile(**counts)


_HALF = Fraction(1, 2)


def _fits(role: Role, profile: Profile) -> bool:
    if profile.cells == 0:
        return role not in {"sku", "description"}
    if role == "line":
        return profile.share(profile.integer) >= _HALF
    if role == "sku":
        return profile.share(profile.sku_like) >= _HALF
    if role == "description":
        return profile.share(profile.wordy) >= _HALF
    if role in {"quantity", "unit_price", "extended"}:
        return profile.share(profile.numeric, with_neutral=True) >= _HALF
    return True


def _preference(role: Role, profile: Profile) -> Fraction:
    """How well a numeric column's values fit a role (the tie-break of equal scores)."""
    if role in {"quantity", "line"}:
        return profile.share(profile.integer)
    if role in {"unit_price", "extended"}:
        return profile.share(profile.money)
    return Fraction(0)


def _assign(
    candidates: Mapping[int, Mapping[Role, Fraction]], profiles: Mapping[int, Profile]
) -> tuple[dict[Role, int], dict[Role, Fraction]]:
    """Unambiguous columns claim their role first; ties go by type profile, then column order."""
    order = sorted(
        candidates,
        key=lambda col: (len(candidates[col]) > 1, -max(candidates[col].values()), col),
    )
    columns: dict[Role, int] = {}
    scores: dict[Role, Fraction] = {}
    for col in order:
        options = sorted(
            (role for role in candidates[col] if role not in columns),
            key=lambda role: (
                -candidates[col][role],
                -_preference(role, profiles[col]),
                ROLES.index(role),
            ),
        )
        for role in options:
            if _fits(role, profiles[col]):
                columns[role] = col
                scores[role] = candidates[col][role]
                break
    return columns, scores


def find_table(sheet: SheetIR, separator: nz.DecimalSeparator, floor: Decimal) -> Table:
    """The header mapping of a visible sheet and whether its table is detected."""
    block = _header_block(sheet)
    if not block:
        return Table(sheet, (), {}, {}, Decimal("0.000"), False)
    header_rows = tuple(row.index for row in block)
    data = [row for row in sheet.rows if not row.hidden and row.index > header_rows[-1]]
    candidates: dict[int, Mapping[Role, Fraction]] = {}
    for col, texts in _column_texts(sheet, block).items():
        for text in texts:
            if scores := role_scores(text):
                candidates[col] = scores
                break
    profiles = {
        col: _profile((cell for row in data for cell in row.cells if cell.col == col), separator)
        for col in candidates
    }
    columns, scores = _assign(candidates, profiles)
    mean = sum((scores.get(role, Fraction(0)) for role in REQUIRED_ROLES), Fraction(0)) / len(
        REQUIRED_ROLES
    )
    confidence = quantize_confidence(mean)
    return Table(sheet, header_rows, columns, scores, confidence, confidence >= floor)
