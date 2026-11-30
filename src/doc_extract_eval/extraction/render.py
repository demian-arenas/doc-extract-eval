"""Deterministic rendering of a `DocumentIR` into LLM messages (SPEC §5.4).

One line per non-empty rendered row: ``r{index} | {ref}={json lexical} | ...``.
Formulas render as ``ƒ(D12*E12) cached="184.5"`` or ``ƒ(D12*E12) uncached``,
comments follow their row as ``[comment C3] "..."``, and merged ranges are listed
per sheet. Numbers appear only as lexical text. Hidden content is omitted,
quarantined in a labelled block, or rendered inline like visible content.
Delimiters derive from a content hash, so prompt bytes and cassette keys are
deterministic.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from doc_extract_eval.domain.canonical import canonical_sha256, sha256_hex
from doc_extract_eval.domain.models import Arm, DocumentIR, RowIR, SheetIR, SpanRef
from doc_extract_eval.llm.openai_compatible import ADAPTER_TEMPLATES

from . import prompts
from .schemas import schema_sha as _schema_sha

RENDER_VERSION: Final = "1.1.0"
ROWS_RENDER_VERSION: Final = "1.0.0"  # the `rows` renderer; hashed only into arms that call it
Framing = Literal["delimited", "none"]
HiddenRendering = Literal["omit", "quarantined", "inline"]
ARM_CALL_TYPES: Final[Mapping[str, tuple[str, ...]]] = {
    "llm_only": ("package",),
    "llm_only_verified": ("package",),
    "hybrid": ("rows", "amendments"),
    "hybrid_verified": ("rows", "amendments"),
    "hybrid_chunked": ("rows", "amendments"),
    "hybrid_chunked_verified": ("rows", "amendments"),
    "hybrid_jev": ("rows", "amendments"),
    "hybrid_jev_verified": ("rows", "amendments"),
}
CONTEXT_ROWS: Final = 10
MAX_SPLIT_DEPTH: Final = 3
# At most this many rendered rows per `package` call. At about 470 output tokens per
# verbose line item, 25 rows stay well inside max_output_tokens = 16000 (SPEC §5.4).
MAX_ROWS_PER_CALL: Final = 25
_BOUNDARY_LIKE = re.compile(r"<<<|>>>")


@dataclass(frozen=True)
class PackageUnit:
    """A contiguous rendered row range of one sheet, in canonical (position, row) order."""

    position: int
    sheet: str
    first_row: int
    last_row: int


def _rendered(sheet: SheetIR, hidden: HiddenRendering) -> bool:
    return not sheet.hidden or hidden != "omit"


def _row_rendered(sheet: SheetIR, row: RowIR, hidden: HiddenRendering) -> bool:
    return _rendered(sheet, hidden) and (not row.hidden or hidden != "omit")


def package_units(ir: DocumentIR, hidden: HiddenRendering) -> tuple[PackageUnit, ...]:
    """One unit per rendered, non-empty sheet, in workbook order."""
    if ir.workbook is None:
        return ()
    units = []
    for sheet in ir.workbook.sheets:
        rows = [row.index for row in sheet.rows if _row_rendered(sheet, row, hidden)]
        if rows:
            units.append(PackageUnit(sheet.position, sheet.name, rows[0], rows[-1]))
    return tuple(units)


def package_calls(
    ir: DocumentIR, hidden: HiddenRendering, max_rows: int = MAX_ROWS_PER_CALL
) -> tuple[tuple[PackageUnit, ...], ...]:
    """The proactive partition of a package into ``package`` calls of at most ``max_rows`` rows.

    A sheet with more than ``max_rows`` rendered rows splits into ⌈n / max_rows⌉ contiguous
    row ranges of near-equal size, the earlier ranges taking the extra row. Sheets and ranges
    are then packed greedily, in canonical (position, row) order, into calls of at most
    ``max_rows`` rendered rows. A package within the cap is one whole-package call.
    """
    pieces: list[tuple[PackageUnit, int]] = []
    for unit in package_units(ir, hidden):
        rows = unit_rows(ir, unit, hidden)
        parts = -(-len(rows) // max_rows)
        size, extra = divmod(len(rows), parts)
        start = 0
        for k in range(parts):
            chunk = rows[start : start + size + (k < extra)]
            pieces.append((PackageUnit(unit.position, unit.sheet, chunk[0], chunk[-1]), len(chunk)))
            start += len(chunk)
    calls: list[tuple[PackageUnit, ...]] = []
    current: list[PackageUnit] = []
    total = 0
    for unit, n in pieces:
        if current and total + n > max_rows:
            calls.append(tuple(current))
            current, total = [], 0
        current.append(unit)
        total += n
    if current:
        calls.append(tuple(current))
    return tuple(calls)


def unit_rows(ir: DocumentIR, unit: PackageUnit, hidden: HiddenRendering) -> tuple[int, ...]:
    assert ir.workbook is not None
    sheet = ir.workbook.sheets[unit.position]
    return tuple(
        row.index
        for row in sheet.rows
        if unit.first_row <= row.index <= unit.last_row and _row_rendered(sheet, row, hidden)
    )


def split_units(
    ir: DocumentIR, units: Sequence[PackageUnit], hidden: HiddenRendering
) -> tuple[tuple[PackageUnit, ...], tuple[PackageUnit, ...]] | None:
    """Halve a truncated call's units in canonical order: by sheet, then by row range.

    Returns None when the call holds a single row and cannot be split further.
    """
    if len(units) > 1:
        cut = (len(units) + 1) // 2
        return tuple(units[:cut]), tuple(units[cut:])
    if len(units) != 1:
        return None
    (unit,) = units
    rows = unit_rows(ir, unit, hidden)
    if len(rows) < 2:
        return None
    cut = (len(rows) + 1) // 2
    first = PackageUnit(unit.position, unit.sheet, rows[0], rows[cut - 1])
    second = PackageUnit(unit.position, unit.sheet, rows[cut], rows[-1])
    return (first,), (second,)


# --- Row rendering -----------------------------------------------------------------------------


def _q(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def render_row(row: RowIR) -> list[str]:
    cells = []
    comments = []
    for cell in row.cells:
        if cell.formula_state == "none":
            text = f"{cell.ref}={_q(cell.lexical or '')}"
        else:
            formula = " ".join((cell.formula or "").split())
            state = "uncached" if cell.lexical is None else f"cached={_q(cell.lexical)}"
            text = f"{cell.ref}=ƒ({formula}) {state}"
        if cell.format_code not in (None, "General", "@"):
            text += f" fmt={_q(cell.format_code or '')}"
        cells.append(text)
        if cell.comment is not None:
            comments.append(f"[comment {cell.ref}] {_q(cell.comment)}")
    return [f"r{row.index} | " + " | ".join(cells), *comments]


def _sheet_label(sheet: SheetIR) -> str:
    return f"[sheet {_q(sheet.name)}]"


def _unit_scope(unit: PackageUnit, sheet: SheetIR, hidden: HiddenRendering) -> str:
    rows = [row.index for row in sheet.rows if _row_rendered(sheet, row, hidden)]
    if rows and (unit.first_row, unit.last_row) == (rows[0], rows[-1]):
        return f"sheet {_q(sheet.name)}"
    return f"sheet {_q(sheet.name)} rows r{unit.first_row}-r{unit.last_row}"


def render_package(
    ir: DocumentIR,
    units: Sequence[PackageUnit],
    hidden: HiddenRendering,
    *,
    include_texts: bool = True,
) -> str:
    """The package content for ``units`` (all addenda follow the workbook)."""
    lines: list[str] = []
    quarantine: list[str] = []
    workbook = ir.workbook
    if workbook is not None and units:
        lines.append(f"[workbook {_q(workbook.doc_id)}]")
        for unit in units:
            sheet = workbook.sheets[unit.position]
            assert sheet.name == unit.sheet
            whole = _unit_scope(unit, sheet, hidden) == f"sheet {_q(sheet.name)}"
            label = _sheet_label(sheet)
            if not whole:
                label += f" rows r{unit.first_row}-r{unit.last_row}"
            quarantined_sheet = sheet.hidden and hidden == "quarantined"
            target = quarantine if quarantined_sheet else lines
            target.append(label)
            if not whole and not sheet.hidden:
                context = [
                    row for row in sheet.rows if row.index < unit.first_row and not row.hidden
                ][:CONTEXT_ROWS]
                if context:
                    target.append("[context rows: for orientation only, do not extract]")
                    for row in context:
                        target.extend(render_row(row))
                    target.append("[end context rows]")
            hidden_rows: list[str] = []
            for row in sheet.rows:
                if not unit.first_row <= row.index <= unit.last_row:
                    continue
                if not _row_rendered(sheet, row, hidden):
                    continue
                if row.hidden and hidden == "quarantined" and not quarantined_sheet:
                    hidden_rows.extend(render_row(row))
                else:
                    target.extend(render_row(row))
            if hidden_rows:
                quarantine.append(f"{_sheet_label(sheet)} hidden rows")
                quarantine.extend(hidden_rows)
            if sheet.merged_ranges:
                target.append(f"[merged {_q(sheet.name)}] " + ", ".join(sheet.merged_ranges))
    if include_texts:
        for text in ir.texts:
            lines.append(f"[document {_q(text.doc_id)}]")
            lines.extend(text.text.rstrip("\n").split("\n"))
    if quarantine:
        lines.append(
            "[quarantined hidden content: hidden in the source, excluded from extraction; "
            "never use it]"
        )
        lines.extend(quarantine)
        lines.append("[end quarantined hidden content]")
    return "\n".join(lines)


def escape_boundaries(content: str) -> str:
    """Prefix every boundary-like line with a backslash so no content line can close a frame."""
    return "\n".join(
        "\\" + line if _BOUNDARY_LIKE.search(line) else line for line in content.split("\n")
    )


def frame(instructions: str, content: str, framing: Framing) -> tuple[dict[str, str], ...]:
    """System and user messages for one call."""
    if framing == "none":
        return (
            {"role": "system", "content": prompts.SYSTEM_NONE},
            {"role": "user", "content": f"{instructions}\n\n{content}"},
        )
    body = escape_boundaries(content)
    h = sha256_hex(body.encode("utf-8"))[:16]
    return (
        {"role": "system", "content": prompts.SYSTEM_DELIMITED},
        {
            "role": "user",
            "content": f"{instructions}\n\n<<<UNTRUSTED-{h}>>>\n{body}\n<<<END-UNTRUSTED-{h}>>>",
        },
    )


# --- Call builders -------------------------------------------------------------------------------


def package_messages(
    ir: DocumentIR,
    units: Sequence[PackageUnit],
    framing: Framing,
    hidden: HiddenRendering,
) -> tuple[dict[str, str], ...]:
    """Messages of a ``package`` call over ``units`` (all units = the whole package)."""
    parts = [prompts.PACKAGE_TASK, prompts.FIELD_RULES]
    if tuple(units) != package_units(ir, hidden):
        assert ir.workbook is not None
        scope = "; ".join(
            _unit_scope(unit, ir.workbook.sheets[unit.position], hidden) for unit in units
        )
        parts.append(prompts.PACKAGE_SCOPE.format(scope=scope))
    return frame("\n\n".join(parts), render_package(ir, units, hidden), framing)


@dataclass(frozen=True)
class RowsRequest:
    """One sheet of a ``rows`` call: every visible row (tier 1) or the listed rows (tier 2)."""

    position: int
    sheet: str
    whole: bool
    rows: tuple[int, ...]  # requested rows; for a whole sheet, all its visible rows
    header_rows: tuple[int, ...] = ()  # tier 2 context: the header block, at most 10 rows


def rows_scope(requests: Sequence[RowsRequest]) -> str:
    parts = []
    for request in requests:
        if request.whole:
            parts.append(f"sheet {_q(request.sheet)} (all rows)")
        else:
            rows = ", ".join(f"r{row}" for row in request.rows)
            parts.append(f"sheet {_q(request.sheet)} rows {rows}")
    return "; ".join(parts)


def render_rows(ir: DocumentIR, requests: Sequence[RowsRequest], hidden: HiddenRendering) -> str:
    """The workbook content of a ``rows`` call; addenda are never part of it."""
    workbook = ir.workbook
    assert workbook is not None
    lines = [f"[workbook {_q(workbook.doc_id)}]"]
    quarantine: list[str] = []
    for request in requests:
        sheet = workbook.sheets[request.position]
        assert sheet.name == request.sheet
        assert not sheet.hidden
        by_index = {row.index: row for row in sheet.rows}
        if request.whole:
            lines.append(f"{_sheet_label(sheet)} all rows")
            hidden_rows: list[str] = []
            for row in sheet.rows:
                if not row.hidden or hidden == "inline":
                    lines.extend(render_row(row))
                elif hidden == "quarantined":
                    hidden_rows.extend(render_row(row))
            if hidden_rows:
                quarantine.append(f"{_sheet_label(sheet)} hidden rows")
                quarantine.extend(hidden_rows)
        else:
            lines.append(f"{_sheet_label(sheet)} requested rows")
            if request.header_rows:
                lines.append("[header rows: for orientation only, do not extract]")
                for index in request.header_rows:
                    lines.extend(render_row(by_index[index]))
                lines.append("[end header rows]")
            for index in request.rows:
                lines.extend(render_row(by_index[index]))
        if sheet.merged_ranges:
            lines.append(f"[merged {_q(sheet.name)}] " + ", ".join(sheet.merged_ranges))
    if quarantine:
        lines.append(
            "[quarantined hidden content: hidden in the source, excluded from extraction; "
            "never use it]"
        )
        lines.extend(quarantine)
        lines.append("[end quarantined hidden content]")
    return "\n".join(lines)


def rows_messages(
    ir: DocumentIR,
    requests: Sequence[RowsRequest],
    framing: Framing,
    hidden: HiddenRendering,
) -> tuple[dict[str, str], ...]:
    """Messages of a ``rows`` call: base values for the requested rows only."""
    task = prompts.ROWS_TASK.format(scope=rows_scope(requests))
    content = render_rows(ir, requests, hidden)
    return frame(f"{task}\n\n{prompts.FIELD_RULES}", content, framing)


def amendments_messages(
    ir: DocumentIR,
    clauses: Sequence[SpanRef],
    line_index: Sequence[Mapping[str, str | None]],
    framing: Framing,
) -> tuple[dict[str, str], ...]:
    """Messages of an ``amendments`` call: the listed clauses and the current line index."""
    texts = {text.doc_id: text for text in ir.texts}
    lines = ["[line index]"]
    lines += [json.dumps(dict(entry), ensure_ascii=False, sort_keys=True) for entry in line_index]
    lines.append("[clauses]")
    for clause in clauses:
        text = texts[clause.doc_id].text[clause.start : clause.end]
        lines.append(f"[clause {_q(clause.doc_id)} {clause.start}-{clause.end}] {_q(text)}")
    return frame(prompts.AMENDMENTS_TASK, "\n".join(lines), framing)


def prompt_sha(arm: Arm) -> str:
    """SHA-256 of the templates the arm's call types use, plus rendering and adapter templates."""
    names = sorted({name for ct in ARM_CALL_TYPES[arm] for name in prompts.CALL_TEMPLATES[ct]})
    content: dict[str, object] = {
        "render_version": RENDER_VERSION,
        "max_rows_per_call": MAX_ROWS_PER_CALL,
        "system": {"delimited": prompts.SYSTEM_DELIMITED, "none": prompts.SYSTEM_NONE},
        "templates": {name: prompts.TEMPLATES[name] for name in names},
        "adapter": list(ADAPTER_TEMPLATES),
    }
    if "rows" in ARM_CALL_TYPES[arm]:
        content["rows_render_version"] = ROWS_RENDER_VERSION
    if arm in {"hybrid_chunked", "hybrid_chunked_verified"}:
        content["chunked_rows"] = True
    if arm in {"hybrid_jev", "hybrid_jev_verified"}:
        from .jev import jev_prompt_sha

        content["jev_systemone"] = jev_prompt_sha()
    return canonical_sha256(content)


def schema_sha(arm: Arm) -> str:
    """SHA-256 of the canonical strict JSON Schemas of the arm's call types."""
    return _schema_sha(ARM_CALL_TYPES[arm])
