"""The OOXML package graph and the bounded sheet row stream (SPEC §4.1 steps 3-5).

Reading order: ``[Content_Types].xml`` (macro and content-type checks), the
root relationships (the workbook part), ``workbook.xml`` (sheet order, state,
``date1904``), the workbook relationships, then ``styles.xml``, the shared
strings, and each sheet with its comments. Counting mode stops after the
workbook relationships and streams the sheets with counters only.

Formula text is copied as a string and never interpreted.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import cast
from urllib.parse import unquote

from doc_extract_eval.domain.a1 import (
    MAX_COLUMN,
    MAX_ROW,
    cell_ref,
    column_index,
    parse_cell,
    parse_range,
    range_ref,
)
from doc_extract_eval.domain.models import (
    CellIR,
    CellKind,
    FormulaState,
    IngestionFinding,
    RowIR,
    SheetIR,
    WorkbookIR,
)
from doc_extract_eval.domain.semantic import resolve_format_code

from .archive import Archive, Budget
from .errors import (
    CellLimitError,
    MalformedPackageError,
    MalformedXMLError,
    MissingPartError,
    SheetLimitError,
    UnsupportedWorkbookError,
)
from .limits import SheetScanStats, SheetState, WorkbookScanStats
from .xmlstream import (
    MAX_DEPTH,
    MAX_RECORD_ELEMENTS,
    Readable,
    iter_events,
    local,
    namespace,
    records,
    rich_text,
)

CONTENT_TYPES = "[Content_Types].xml"
SPREADSHEET_MAIN = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.template.main+xml",
    }
)
MACRO_MARKERS = ("macroenabled", "vbaproject")
SHEET_STATES: frozenset[str] = frozenset({"visible", "hidden", "veryHidden"})
SHEET_RELS = frozenset(
    {"worksheet", "chartsheet", "dialogsheet", "xlMacrosheet", "xlIntlMacrosheet"}
)
MACRO_SHEET_RELS = frozenset({"xlMacrosheet", "xlIntlMacrosheet"})
WORKBOOK_RELS = SHEET_RELS | {"styles", "sharedStrings"}
CELL_KINDS: dict[str | None, CellKind] = {
    None: "number",
    "n": "number",
    "s": "text",
    "str": "text",
    "inlineStr": "text",
    "d": "text",
    "b": "bool",
    "e": "error",
}
BOOLS = {"1": "TRUE", "0": "FALSE", "true": "TRUE", "false": "FALSE"}
ROW_CLOCK_INTERVAL = 1024
CELL_CLOCK_INTERVAL = 4096  # so one very wide row cannot outrun the wall-clock budget
MAX_DECIMAL_EXPONENT = 1000  # Excel numbers are IEEE doubles, |exponent| <= 324
_FAST_REF = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})\Z")

Format = tuple[int | None, str | None]
GENERAL: Format = (0, "General")


def _uint(value: str | None, part: str, what: str) -> int:
    if value is None or not (value.isascii() and value.isdigit()) or len(value) > 10:
        raise MalformedXMLError(f"{part}: {what} is not a non-negative integer", part=part)
    return int(value)


# --- Package graph --------------------------------------------------------------------


def rels_part(source: str) -> str:
    folder, _, name = source.rpartition("/")
    return f"{folder}/_rels/{name}.rels" if folder else f"_rels/{name}.rels"


def resolve_target(source: str, target: str, rels: str) -> str:
    """The part a relationship target names, relative to its source part's folder."""
    path = unquote(target.partition("#")[0]).replace("\\", "/")
    segments = [] if path.startswith("/") else source.split("/")[:-1]
    for segment in path.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            if not segments:
                raise MalformedPackageError(
                    f"{rels}: a relationship target lies outside the package",
                    part=rels,
                    reason="target_outside_package",
                )
            segments.pop()
        else:
            segments.append(segment)
    if not segments:
        raise MalformedPackageError(
            f"{rels}: a relationship target is empty", part=rels, reason="empty_target"
        )
    return "/".join(segments)


@dataclass(frozen=True, slots=True)
class Rel:
    type: str  # the last segment of the relationship type URI
    target: str  # the resolved part name


def read_rels(archive: Archive, source: str, wanted: frozenset[str]) -> dict[str, Rel]:
    """The internal relationships of ``source`` whose type is in ``wanted``, by ``Id``.

    Every internal target must stay inside the package. A wanted type may not
    be external, and a macro project relationship is unsupported.
    """
    part = rels_part(source)
    if not archive.has(part):
        return {}
    limit = len(archive.members)
    found: dict[str, Rel] = {}
    stream = archive.open(part)
    for _, elem in records(stream, part, {("Relationships", "Relationship")}, "Relationships"):
        rtype = (elem.get("Type") or "").rpartition("/")[2]
        rid, target = elem.get("Id"), elem.get("Target")
        if rid is None or target is None:
            raise MalformedXMLError(f"{part}: relationship without Id or Target", part=part)
        if rtype == "vbaProject":
            raise UnsupportedWorkbookError(f"{part}: VBA project relationship", part=part)
        if elem.get("TargetMode") == "External":
            if rtype in wanted:
                raise MalformedPackageError(
                    f"{part}: a {rtype} relationship points outside the package",
                    part=part,
                    reason="external_target",
                )
            continue
        resolved = resolve_target(source, target, part)
        if rtype not in wanted:
            continue
        if rid in found:
            raise MalformedPackageError(
                f"{part}: duplicate relationship Id", part=part, reason="duplicate_id"
            )
        if len(found) >= limit:
            raise MalformedPackageError(
                f"{part}: more relationships than package members", part=part, reason="rel_count"
            )
        found[rid] = Rel(rtype, resolved)
    return found


def check_content_types(archive: Archive) -> tuple[dict[str, str], dict[str, str]]:
    """(overrides by lowercase part name, defaults by lowercase extension); rejects macros."""
    for key in archive.members:
        if key.rpartition("/")[2] == "vbaproject.bin":
            raise UnsupportedWorkbookError("macro-enabled workbook (VBA project part)")
    if not archive.has(CONTENT_TYPES):
        raise MissingPartError(f"missing part {CONTENT_TYPES}", part=CONTENT_TYPES)
    overrides: dict[str, str] = {}
    defaults: dict[str, str] = {}
    limit = len(archive.members)
    stream = archive.open(CONTENT_TYPES)
    wanted = {("Types", "Default"), ("Types", "Override")}
    for _, elem in records(stream, CONTENT_TYPES, wanted, "Types"):
        content_type = (elem.get("ContentType") or "").strip().lower()
        if any(marker in content_type for marker in MACRO_MARKERS):
            raise UnsupportedWorkbookError("macro-enabled workbook (content type)")
        if local(elem.tag) == "Default":
            defaults[(elem.get("Extension") or "").lower()] = content_type
        else:
            overrides[(elem.get("PartName") or "").lstrip("/").lower()] = content_type
        if len(overrides) > limit or len(defaults) > limit:
            raise MalformedPackageError(
                f"{CONTENT_TYPES}: more entries than package members",
                part=CONTENT_TYPES,
                reason="content_type_count",
            )
    return overrides, defaults


@dataclass(frozen=True, slots=True)
class SheetEntry:
    name: str
    position: int
    state: SheetState
    part: str


@dataclass(frozen=True, slots=True)
class Package:
    part: str  # the workbook part
    date1904: bool
    sheets: tuple[SheetEntry, ...]
    styles: str | None
    shared_strings: str | None


def _workbook_part(archive: Archive) -> str:
    overrides, defaults = check_content_types(archive)
    office = list(read_rels(archive, "", frozenset({"officeDocument"})).values())
    if not office:
        raise MissingPartError("no officeDocument relationship", part=rels_part(""))
    if len(office) > 1:
        raise MalformedPackageError(
            "more than one officeDocument relationship", part=rels_part(""), reason="office_count"
        )
    part = office[0].target
    content_type = overrides.get(part.lower()) or defaults.get(part.rpartition(".")[2].lower())
    if content_type not in SPREADSHEET_MAIN:
        raise UnsupportedWorkbookError("the main part is not a spreadsheet workbook", part=part)
    return part


def open_package(archive: Archive, budget: Budget) -> Package:
    part = _workbook_part(archive)
    max_sheets = budget.limits.max_sheets
    date1904 = False
    declared: list[tuple[str, str, str]] = []  # (name, state, relationship id)
    wanted = {("workbook", "workbookPr"), ("sheets", "sheet")}
    for _, elem in records(archive.open(part), part, wanted, "workbook"):
        if local(elem.tag) == "workbookPr":
            date1904 = (elem.get("date1904") or "").lower() in ("1", "true")
            continue
        if len(declared) >= max_sheets:
            raise SheetLimitError(
                f"workbook declares more than {max_sheets} sheets",
                sheets=len(declared) + 1,
                limit=max_sheets,
            )
        name, state = elem.get("name"), elem.get("state", "visible")
        rid = next((value for key, value in elem.attrib.items() if key.endswith("}id")), None)
        position = len(declared)
        if name is None or rid is None:
            raise MalformedXMLError(f"{part}: sheet without a name or r:id", part=part)
        if state not in SHEET_STATES:
            raise MalformedXMLError(f"{part}: unknown sheet state", part=part, position=position)
        if not 1 <= len(name) <= 31:
            raise MalformedXMLError(
                f"{part}: sheet names are 1 to 31 characters", part=part, position=position
            )
        if any(name.casefold() == other.casefold() for other, _, _ in declared):
            raise MalformedXMLError(f"{part}: duplicate sheet name", part=part, position=position)
        declared.append((name, state, rid))
    rels = read_rels(archive, part, WORKBOOK_RELS)
    sheets: list[SheetEntry] = []
    for name, state, rid in declared:
        rel = rels.get(rid)
        if rel is None or rel.type not in SHEET_RELS:
            raise MalformedPackageError(
                f"{part}: a sheet has no sheet relationship",
                part=rels_part(part),
                reason="sheet_rel",
            )
        if rel.type in MACRO_SHEET_RELS:
            raise UnsupportedWorkbookError("macro-enabled workbook (macro sheet)", part=rel.target)
        if rel.type == "worksheet":  # chart and dialog sheets hold no cells
            sheets.append(SheetEntry(name, len(sheets), cast(SheetState, state), rel.target))
    by_type = {rel.type: rel.target for rel in reversed(rels.values())}  # first one wins
    return Package(
        part, date1904, tuple(sheets), by_type.get("styles"), by_type.get("sharedStrings")
    )


# --- Styles, shared strings, comments ---------------------------------------------------


def read_styles(archive: Archive, part: str | None) -> list[Format]:
    """(numFmtId, format code) for each ``cellXfs`` entry; one General entry when there are none."""
    if part is None:
        return [GENERAL]
    custom: dict[int, str] = {}
    xf_ids: list[int] = []
    wanted = {("numFmts", "numFmt"), ("cellXfs", "xf")}
    for _, elem in records(archive.open(part), part, wanted, "styleSheet"):
        if local(elem.tag) == "numFmt":
            code = elem.get("formatCode")
            if code is None:
                raise MalformedXMLError(f"{part}: numFmt without formatCode", part=part)
            custom[_uint(elem.get("numFmtId"), part, "numFmtId")] = code
        else:
            xf_ids.append(_uint(elem.get("numFmtId", "0"), part, "numFmtId"))
    if not xf_ids:
        return [GENERAL]
    shared: dict[int, Format] = {}
    return [shared.setdefault(fid, (fid, resolve_format_code(fid, custom))) for fid in xf_ids]


def read_shared_strings(archive: Archive, part: str | None, max_cells: int) -> list[str]:
    if part is None:
        return []
    strings: list[str] = []
    for _, elem in records(archive.open(part), part, {("sst", "si")}, "sst"):
        if len(strings) >= max_cells:
            raise CellLimitError(
                f"{part}: more shared strings than the cell limit",
                part=part,
                limit=max_cells,
                reason="shared_strings",
            )
        strings.append(rich_text(elem))
    return strings


def read_comments(archive: Archive, sheet_part: str, max_cells: int) -> dict[tuple[int, int], str]:
    """Comment text by (row, column) for one sheet."""
    comments: dict[tuple[int, int], str] = {}
    for rel in read_rels(archive, sheet_part, frozenset({"comments"})).values():
        part = rel.target
        wanted = {("commentList", "comment")}
        for _, elem in records(archive.open(part), part, wanted, "comments"):
            try:
                key = parse_cell(elem.get("ref") or "")
            except ValueError:
                raise MalformedXMLError(f"{part}: invalid comment ref", part=part) from None
            if key in comments:
                raise MalformedXMLError(
                    f"{part}: two comments on one cell", part=part, cell=cell_ref(*key)
                )
            if len(comments) >= max_cells:
                raise CellLimitError(
                    f"{part}: more comments than the cell limit",
                    part=part,
                    limit=max_cells,
                    reason="comments",
                )
            text = next((child for child in elem if local(child.tag) == "text"), None)
            comments[key] = "" if text is None else rich_text(text)
    return comments


# --- The sheet row stream ----------------------------------------------------------------


class ColumnRanges:
    """Hidden ``<col>`` ranges, coalesced into sorted disjoint intervals for O(log N) lookup.

    Ranges may arrive unsorted and overlapping; they are merged lazily on the first
    lookup after an addition, so a sheet declaring thousands of ``<col>`` entries costs
    one sort, and each cell then costs one binary search instead of a linear scan.
    """

    def __init__(self) -> None:
        self._pending: list[tuple[int, int]] = []
        self.starts: list[int] = []
        self.ends: list[int] = []
        self.added = 0

    def __bool__(self) -> bool:
        return bool(self.starts or self._pending)

    def add(self, lo: int, hi: int) -> None:
        self._pending.append((lo, hi))
        self.added += 1

    def _merge(self) -> None:
        merged: list[list[int]] = []
        for lo, hi in sorted([*zip(self.starts, self.ends, strict=True), *self._pending]):
            if merged and lo <= merged[-1][1] + 1:
                merged[-1][1] = max(merged[-1][1], hi)
            else:
                merged.append([lo, hi])
        self.starts = [lo for lo, _ in merged]
        self.ends = [hi for _, hi in merged]
        self._pending.clear()

    def intervals(self) -> list[tuple[int, int]]:
        if self._pending:
            self._merge()
        return list(zip(self.starts, self.ends, strict=True))

    def __contains__(self, col: int) -> bool:
        if self._pending:
            self._merge()
        i = bisect_right(self.starts, col) - 1
        return i >= 0 and col <= self.ends[i]


@dataclass
class SheetScan:
    rows: list[RowIR] = field(default_factory=list)
    cells: int = 0
    rows_with_cells: int = 0
    hidden_rows: int = 0
    hidden_cols: ColumnRanges = field(default_factory=ColumnRanges)
    hidden_col_cells: list[str] = field(default_factory=list)
    styled_empty: int = 0
    declared: str | None = None
    merged: list[str] = field(default_factory=list)
    bounds: list[int] = field(default_factory=list)  # min row, min col, max row, max col

    @property
    def extent(self) -> str | None:
        return range_ref(*self.bounds) if self.bounds else None


def _is_zero_dim(raw: str | None) -> bool:
    """True when an OOXML row height or column width attribute parses as <= 0."""
    if raw is None or not raw.strip():
        return False
    try:
        value = Decimal(raw.strip())
    except InvalidOperation:
        return False
    return value.is_finite() and value <= 0


@dataclass
class CellContext:
    """What building a `CellIR` needs; counting mode has none."""

    strings: Sequence[str]
    styles: Sequence[Format]
    comments: dict[tuple[int, int], str]  # entries are popped as cells claim them


def _malformed(part: str, message: str, **detail: str | int | None) -> MalformedXMLError:
    return MalformedXMLError(f"{part}: {message}", part=part, **detail)


def _style(value: str | None, styles: Sequence[Format], part: str) -> Format:
    index = 0 if value is None else _uint(value, part, "cell style")
    return styles[index] if index < len(styles) else (None, None)


def _value(
    t: str | None, v: str | None, inline: ET.Element | None, strings: Sequence[str], part: str
) -> str | None:
    if t == "s":
        index = _uint(v, part, "shared string index")
        if index >= len(strings):
            raise _malformed(part, "shared string index out of range")
        return strings[index]
    if t == "inlineStr" and inline is not None:
        return rich_text(inline)
    if t == "b":
        lexical = BOOLS.get(v or "")
        if lexical is None:
            raise _malformed(part, "boolean cell is not 0 or 1")
        return lexical
    return v


def _check_number(lexical: str, part: str, row: int, col: int) -> None:
    """A numeric lexical must be a finite decimal of bounded magnitude and precision.

    The bound keeps the canonical positional rendering of the semantic hash
    small: ``1E+999999999`` would otherwise render as a billion digits.
    """
    try:
        value = Decimal(lexical.strip())
    except InvalidOperation:
        raise _malformed(part, "a number cell is not a decimal", cell=cell_ref(row, col)) from None
    exponent = value.as_tuple().exponent
    if (
        not isinstance(exponent, int)
        or value.adjusted() > MAX_DECIMAL_EXPONENT
        or exponent < -MAX_DECIMAL_EXPONENT
    ):
        raise _malformed(part, "a number cell is out of range", cell=cell_ref(row, col))


def _cell(
    elem: ET.Element,
    row: int,
    col: int,
    children: tuple[ET.Element | None, ET.Element | None, ET.Element | None],
    context: CellContext,
    part: str,
) -> CellIR:
    v, f, inline = children
    attrib = elem.attrib
    t = attrib.get("t")
    kind = CELL_KINDS[t]
    v_text = None if v is None else v.text
    formula: str | None = None
    state: FormulaState = "none"
    if f is not None:
        formula = f.text or ""  # kept verbatim, never evaluated
        state = "cached" if v_text or (t == "inlineStr" and inline is not None) else "uncached"
    lexical = None if state == "uncached" else _value(t, v_text, inline, context.strings, part)
    if kind == "number" and lexical is not None:
        _check_number(lexical, part, row, col)
    fid, code = _style(attrib.get("s"), context.styles, part)
    ref = cell_ref(row, col)
    try:
        return CellIR(
            ref=ref,
            row=row,
            col=col,
            kind=kind,
            lexical=lexical,
            formula=formula,
            formula_state=state,
            num_fmt_id=fid,
            format_code=code,
            comment=context.comments.pop((row, col), None),
        )
    except ValueError:
        raise _malformed(part, f"cell {ref} is invalid", cell=ref) from None


def scan_sheet(
    stream: Readable, part: str, budget: Budget, cells_before: int, context: CellContext | None
) -> SheetScan:
    """Stream one worksheet; ``context`` None counts cells without building the IR.

    Every element is removed from its parent when it ends (a cell when its
    row has used it, a row once it is recorded), so the resident tree is the
    current row and its cells. Rows and columns must increase strictly.
    """
    max_cells = budget.limits.max_cells
    total = cells_before
    scan = SheetScan()
    stack: list[ET.Element] = []
    sheet_data = row_tag = c_tag = v_tag = f_tag = is_tag = ""
    dimension_tag = merges_tag = merge_tag = cols_tag = col_tag = ""
    in_row = in_cell = False
    cell_elements = 0
    row_index = prev_row = prev_col = 0
    row_digits = ""
    row_hidden = False
    row_cells: list[CellIR] = []
    row_count = 0
    rows_seen = cells_seen = 0
    letters_cache: dict[str, int] = {}
    for event, elem in iter_events(stream, part):
        if event == "start":
            depth = len(stack)
            if depth >= MAX_DEPTH:
                raise _malformed(part, "nesting is too deep", reason="depth")
            if in_cell:
                cell_elements += 1
                if cell_elements > MAX_RECORD_ELEMENTS:
                    raise _malformed(part, "a cell is too large", reason="record_size")
            elif depth == 3 and in_row and elem.tag == c_tag:
                in_cell, cell_elements = True, 0
            elif depth == 2 and elem.tag == col_tag and stack[1].tag == cols_tag:
                col_hidden = elem.get("hidden") in ("1", "true") or (
                    elem.get("customWidth") in ("1", "true") and _is_zero_dim(elem.get("width"))
                )
                if col_hidden and scan.hidden_cols.added < MAX_COLUMN:
                    cmin = _uint(elem.get("min"), part, "col min")
                    cmax = _uint(elem.get("max"), part, "col max")
                    if 1 <= cmin <= cmax <= MAX_COLUMN:
                        scan.hidden_cols.add(cmin, cmax)
            elif depth == 2 and elem.tag == row_tag and stack[1].tag == sheet_data:
                r = elem.get("r")
                row_index = prev_row + 1 if r is None else _uint(r, part, "row number")
                if row_index <= prev_row or row_index > MAX_ROW:
                    raise _malformed(part, "row numbers must increase", row=row_index)
                prev_row, prev_col = row_index, 0
                row_digits = str(row_index)
                row_hidden = elem.get("hidden") in ("1", "true") or (
                    elem.get("customHeight") in ("1", "true") and _is_zero_dim(elem.get("ht"))
                )
                in_row = True
                row_cells, row_count = [], 0
            elif depth == 0:
                if local(elem.tag) != "worksheet":
                    raise _malformed(part, "document element is not <worksheet>", reason="root")
                ns = namespace(elem.tag)
                dimension_tag, merges_tag, merge_tag = (
                    ns + "dimension",
                    ns + "mergeCells",
                    ns + "mergeCell",
                )
                cols_tag, col_tag = ns + "cols", ns + "col"
                sheet_data, row_tag, c_tag = ns + "sheetData", ns + "row", ns + "c"
                v_tag, f_tag, is_tag = ns + "v", ns + "f", ns + "is"
            stack.append(elem)
            continue

        stack.pop()
        depth = len(stack)
        if in_cell:
            if depth > 3:
                continue  # inside the cell: kept until the cell ends
            in_cell = False
            stack[-1].remove(elem)
            ref = elem.get("r")
            if ref is None:
                col = prev_col + 1
            else:
                match = _FAST_REF.match(ref)
                if match is not None:
                    letters, digits = match.groups()
                    found = letters_cache.get(letters)
                    if found is None:
                        try:
                            found = letters_cache[letters] = column_index(letters)
                        except ValueError:
                            raise _malformed(part, "cell column out of range") from None
                    col = found
                    if digits != row_digits:
                        raise _malformed(part, "a cell lies outside its row", row=row_index)
                else:
                    try:
                        cell_row, col = parse_cell(ref)
                    except ValueError:
                        raise _malformed(part, "invalid cell reference", row=row_index) from None
                    if cell_row != row_index:
                        raise _malformed(part, "a cell lies outside its row", row=row_index)
            if col <= prev_col or col > MAX_COLUMN:
                raise _malformed(part, "cell columns must increase", row=row_index)
            prev_col = col
            cells_seen += 1
            if cells_seen % CELL_CLOCK_INTERVAL == 0:
                budget.check_clock()
            v = f = inline = None
            for child in elem:
                tag = child.tag
                if tag == v_tag:
                    if v is not None:
                        raise _malformed(part, "a cell has two values", row=row_index)
                    v = child
                elif tag == f_tag:
                    if f is not None:
                        raise _malformed(part, "a cell has two formulas", row=row_index)
                    f = child
                elif tag == is_tag:
                    if inline is not None:
                        raise _malformed(part, "a cell has two inline strings", row=row_index)
                    inline = child
            if f is None and inline is None and (v is None or not v.text):
                scan.styled_empty += 1
                continue
            if elem.get("t") not in CELL_KINDS:
                raise _malformed(part, "unknown cell type", row=row_index)
            total += 1
            if total > max_cells:
                raise CellLimitError(
                    f"more than {max_cells} non-empty cells",
                    part=part,
                    cells=total,
                    limit=max_cells,
                )
            if scan.hidden_cols and col in scan.hidden_cols:
                if context is not None:
                    context.comments.pop((row_index, col), None)
                    scan.hidden_col_cells.append(cell_ref(row_index, col))
                continue
            row_count += 1
            bounds = scan.bounds
            if not bounds:
                scan.bounds = [row_index, col, row_index, col]
            else:
                if col < bounds[1]:
                    bounds[1] = col
                if col > bounds[3]:
                    bounds[3] = col
                bounds[2] = row_index
            if context is not None:
                row_cells.append(_cell(elem, row_index, col, (v, f, inline), context, part))
            continue

        tag = elem.tag
        if depth == 2 and in_row and tag == row_tag:
            in_row = False
            if row_count:
                scan.rows_with_cells += 1
                scan.hidden_rows += row_hidden
                if context is not None:
                    scan.rows.append(
                        RowIR(index=row_index, hidden=row_hidden, cells=tuple(row_cells))
                    )
            rows_seen += 1
            if rows_seen % ROW_CLOCK_INTERVAL == 0:
                budget.check_clock()
        elif depth == 1 and tag == dimension_tag:
            try:
                scan.declared = range_ref(*parse_range(elem.get("ref") or ""))
            except ValueError:
                raise _malformed(part, "invalid dimension ref", reason="dimension") from None
        elif depth == 2 and tag == merge_tag and stack[1].tag == merges_tag:
            if len(scan.merged) >= max_cells:
                raise CellLimitError(
                    f"{part}: more merged ranges than the cell limit",
                    part=part,
                    limit=max_cells,
                    reason="merged_ranges",
                )
            try:
                scan.merged.append(range_ref(*parse_range(elem.get("ref") or "")))
            except ValueError:
                raise _malformed(part, "invalid merged range", reason="merge") from None
        if depth:
            stack[-1].remove(elem)
    scan.cells = total - cells_before
    return scan


# --- Assembly --------------------------------------------------------------------------------


def read_workbook(
    archive: Archive, budget: Budget, doc_id: str, byte_sha256: str
) -> tuple[WorkbookIR, tuple[IngestionFinding, ...]]:
    """The workbook IR plus findings the IR cannot imply (comments on cells without a value)."""
    package = open_package(archive, budget)
    max_cells = budget.limits.max_cells
    styles = read_styles(archive, package.styles)
    strings = read_shared_strings(archive, package.shared_strings, max_cells)
    sheets: list[SheetIR] = []
    findings: list[IngestionFinding] = []
    cells = 0
    for entry in package.sheets:
        context = CellContext(strings, styles, read_comments(archive, entry.part, max_cells))
        scan = scan_sheet(archive.open(entry.part), entry.part, budget, cells, context)
        cells += scan.cells
        try:
            sheets.append(
                SheetIR(
                    name=entry.name,
                    position=entry.position,
                    state=entry.state,
                    declared_dimension=scan.declared,
                    observed_extent=scan.extent,
                    merged_ranges=tuple(scan.merged),
                    rows=tuple(scan.rows),
                    styled_empty_cells=scan.styled_empty,
                )
            )
        except ValueError:
            raise _malformed(entry.part, "sheet is invalid") from None
        if scan.hidden_col_cells:
            findings.append(
                IngestionFinding(
                    kind="hidden_columns",
                    doc_id=doc_id,
                    sheet=entry.name,
                    cells=tuple(scan.hidden_col_cells),
                    count=len(scan.hidden_col_cells),
                    detail="cells in hidden or zero-width columns excluded from extraction",
                )
            )
        if context.comments:
            orphans = tuple(cell_ref(*key) for key in sorted(context.comments))
            findings.append(
                IngestionFinding(
                    kind="comments_present",
                    doc_id=doc_id,
                    sheet=entry.name,
                    cells=orphans,
                    count=len(orphans),
                    detail="comments on cells without a value",
                )
            )
    try:
        workbook = WorkbookIR(
            doc_id=doc_id,
            date1904=package.date1904,
            sheets=tuple(sheets),
            byte_sha256=byte_sha256,
        )
    except ValueError:
        raise _malformed(package.part, "workbook is invalid") from None
    return workbook, tuple(findings)


def count_cells(archive: Archive, budget: Budget) -> WorkbookScanStats:
    package = open_package(archive, budget)
    stats: list[SheetScanStats] = []
    cells = 0
    for entry in package.sheets:
        scan = scan_sheet(archive.open(entry.part), entry.part, budget, cells, None)
        cells += scan.cells
        stats.append(
            SheetScanStats(
                name=entry.name,
                position=entry.position,
                state=entry.state,
                cells=scan.cells,
                rows=scan.rows_with_cells,
                hidden_rows=scan.hidden_rows,
                styled_empty_cells=scan.styled_empty,
                declared_dimension=scan.declared,
                observed_extent=scan.extent,
            )
        )
    return WorkbookScanStats(sheets=tuple(stats), inflated_bytes=budget.inflated)
