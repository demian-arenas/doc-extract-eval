"""Hostile inputs (SPEC §6.1 `hostile`), each labelled with its expected §3 error.

Generated on demand into a gitignored directory and never committed. Archives
whose headers must lie are assembled by hand (:func:`raw_zip`), because
``zipfile`` always writes honest headers.
"""

from __future__ import annotations

import dataclasses
import json
import struct
import zlib
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from doc_extract_eval.domain.a1 import cell_ref
from doc_extract_eval.domain.models import WorkbookIR

from .model import SheetDraft, make_workbook, number_cell, text_cell
from .xlsx import CT_MACRO_MAIN, NS_MAIN, XML_DECL, workbook_parts, zip_bytes

MIB = 1 << 20
GIB = 1 << 30
CELL_CAP = 1_000_000
CFB_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
SHEET_PART = "xl/worksheets/sheet1.xml"
SHEET_HEAD = f'{XML_DECL}<worksheet xmlns="{NS_MAIN}">'.encode()


@dataclass(frozen=True)
class HostileCase:
    name: str
    filename: str
    expected_code: str
    http_status: int
    build: Callable[[], bytes]
    limits_override: dict[str, str] = field(default_factory=dict)
    note: str = ""

    def label(self) -> dict[str, object]:
        return {
            "name": self.name,
            "file": self.filename,
            "expected_code": self.expected_code,
            "http_status": self.http_status,
            "limits_override": self.limits_override,
            "note": self.note,
        }


def small_workbook() -> WorkbookIR:
    sheet = SheetDraft(name="Quote")
    sheet.put(text_cell(1, 1, "Description"))
    sheet.put(text_cell(1, 2, "Qty"))
    for row in range(2, 5):
        sheet.put(text_cell(row, 1, f"hex nut type {row}"))
        sheet.put(number_cell(row, 2, row * 10))
    return make_workbook("hostile.xlsx", [sheet])


def with_sheet(data: bytes) -> bytes:
    """The small workbook with its sheet part replaced by ``data``."""
    parts = workbook_parts(small_workbook())
    return zip_bytes([(name, data if name == SHEET_PART else part) for name, part in parts])


def sheet_part() -> bytes:
    return dict(workbook_parts(small_workbook()))[SHEET_PART]


# --- Hand-built archives -----------------------------------------------------------


@dataclass(frozen=True)
class RawMember:
    """A deflated ZIP member whose headers may declare a size other than its real one."""

    name: str
    deflated: bytes
    crc: int
    real_size: int
    declared_size: int

    @property
    def ratio(self) -> float:
        return self.declared_size / len(self.deflated)


def honest(name: str, data: bytes) -> RawMember:
    c = zlib.compressobj(6, zlib.DEFLATED, -15)
    deflated = c.compress(data) + c.flush()
    return RawMember(name, deflated, zlib.crc32(data), len(data), len(data))


def repeated(
    name: str, block: bytes, count: int, prefix: bytes = b"", suffix: bytes = b""
) -> RawMember:
    """``prefix + block * count + suffix``, deflated by repeating one full-flushed block.

    A full flush resets the compressor's history, so the compressed block is
    self-contained and may be concatenated ``count`` times; the archive stays
    small while its member inflates to the full size.
    """
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    head = c.compress(prefix) + c.flush(zlib.Z_FULL_FLUSH)
    body = c.compress(block) + c.flush(zlib.Z_FULL_FLUSH)
    tail = c.compress(suffix) + c.flush(zlib.Z_FINISH)
    crc = zlib.crc32(prefix)
    for _ in range(count):
        crc = zlib.crc32(block, crc)
    crc = zlib.crc32(suffix, crc)
    size = len(prefix) + len(block) * count + len(suffix)
    return RawMember(name, head + body * count + tail, crc, size, size)


def raw_zip(members: Sequence[RawMember]) -> bytes:
    """A ZIP (no ZIP64) whose local and central headers carry each ``declared_size``."""
    out = bytearray()
    central = bytearray()
    for m in members:
        name = m.name.encode()
        offset = len(out)
        common = (20, 0, 8, 0, 0x21, m.crc, len(m.deflated), m.declared_size, len(name))
        out += struct.pack("<IHHHHHIIIHH", 0x04034B50, *common, 0) + name + m.deflated
        central += struct.pack(
            "<IHHHHHHIIIHHHHHII", 0x02014B50, 0x0314, *common, 0, 0, 0, 0, 0o644 << 16, offset
        )
        central += name
    end = struct.pack(
        "<IHHHHIIH", 0x06054B50, 0, 0, len(members), len(members), len(central), len(out), 0
    )
    return bytes(out + central + end)


def with_member(member: RawMember) -> bytes:
    """The small workbook as a hand-built archive whose sheet part is ``member``."""
    parts = workbook_parts(small_workbook())
    return raw_zip([member if name == member.name else honest(name, data) for name, data in parts])


# --- Cases -------------------------------------------------------------------------


def truncated_xml() -> bytes:
    xml = sheet_part()
    return with_sheet(xml[: len(xml) // 2])


def mismatched_tag() -> bytes:
    return with_sheet(sheet_part().replace(b"</row>", b"</rows>", 1))


def billion_laughs() -> bytes:
    entities = '<!ENTITY lol0 "lol">' + "".join(
        f'<!ENTITY lol{k} "{f"&lol{k - 1};" * 10}">' for k in range(1, 10)
    )
    xml = (
        f'<?xml version="1.0"?><!DOCTYPE worksheet [{entities}]><worksheet xmlns="{NS_MAIN}">'
        '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>&lol9;</t></is></c></row>'
        "</sheetData></worksheet>"
    )
    return with_sheet(xml.encode())


def cfb_header() -> bytes:
    return CFB_MAGIC + bytes(504)


def not_zip() -> bytes:
    return b"This file is a plain text note and not a spreadsheet package.\n" * 4


def honest_bomb() -> bytes:
    """1 GiB of XML whitespace at about 1000:1, sizes honest: the ratio cap fires first."""
    return with_member(repeated(SHEET_PART, b" " * MIB, GIB // MIB))


def noise(size: int) -> bytes:
    """``size`` bytes of deterministic hex digits (compresses to about half)."""
    digits = b"".join(f"{zlib.crc32(k.to_bytes(4, 'big')):08x}".encode() for k in range(size // 8))
    return digits[:size]


def declared_size_bomb() -> bytes:
    """A part honestly declared above 128 MiB whose ratio stays under 200:1."""
    block = b" " * (MIB - 16 * 1024) + noise(16 * 1024)
    return with_member(repeated(SHEET_PART, block, 130))


def lying_header_bomb() -> bytes:
    """Declares a few KiB; inflates past 128 MiB of XML comment: only the stream counter sees it."""
    member = repeated(
        SHEET_PART, b" " * MIB, 130, SHEET_HEAD + b"<!--", b"--><sheetData/></worksheet>"
    )
    return with_member(dataclasses.replace(member, declared_size=2 * len(member.deflated)))


def size_lie_below_caps() -> bytes:
    """A valid sheet whose headers understate its size by 100 bytes, far below every cap."""
    member = honest(SHEET_PART, sheet_part())
    return with_member(dataclasses.replace(member, declared_size=member.real_size - 100))


def dense_sheet(cells: int, width: int = 100) -> bytes:
    def rows() -> Iterator[bytes]:
        for r in range(1, -(-cells // width) + 1):
            n = min(width, cells - (r - 1) * width)
            body = "".join(f'<c r="{cell_ref(r, c)}"><v>{c}</v></c>' for c in range(1, n + 1))
            yield f'<row r="{r}">{body}</row>'.encode()

    return SHEET_HEAD + b"<sheetData>" + b"".join(rows()) + b"</sheetData></worksheet>"


def cell_count_bomb() -> bytes:
    return with_sheet(dense_sheet(CELL_CAP + 1))


def slow_parse() -> bytes:
    """A large but legal sheet; the case sets a wall-clock budget it cannot meet."""
    return with_sheet(dense_sheet(200_000))


def macro_enabled() -> bytes:
    parts = workbook_parts(small_workbook(), main_content_type=CT_MACRO_MAIN)
    return zip_bytes([*parts, ("xl/vbaProject.bin", bytes(64))])


def rels_outside_package() -> bytes:
    return zip_bytes(workbook_parts(small_workbook(), sheet_target_prefix="../../outside/"))


CASES: tuple[HostileCase, ...] = (
    HostileCase(
        "truncated_xml", "truncated-xml.xlsx", "ingestion.malformed_xml", 422, truncated_xml
    ),
    HostileCase(
        "mismatched_tag", "mismatched-tag.xlsx", "ingestion.malformed_xml", 422, mismatched_tag
    ),
    HostileCase(
        "billion_laughs", "billion-laughs.xlsx", "ingestion.forbidden_dtd", 422, billion_laughs
    ),
    HostileCase("cfb_header", "cfb-header.xlsx", "ingestion.legacy_or_encrypted", 415, cfb_header),
    HostileCase("not_zip", "not-zip.xlsx", "ingestion.not_zip", 415, not_zip),
    HostileCase(
        "zip_bomb_honest_header",
        "bomb-honest.xlsx",
        "ingestion.limit.compression_ratio",
        413,
        honest_bomb,
        note="1 GiB part at about 1000:1; sizes honest",
    ),
    HostileCase(
        "declared_size_bomb",
        "bomb-declared.xlsx",
        "ingestion.limit.decompressed",
        413,
        declared_size_bomb,
        note="130 MiB part declared honestly; ratio under 200:1",
    ),
    HostileCase(
        "lying_header_bomb",
        "bomb-lying.xlsx",
        "ingestion.limit.decompressed",
        413,
        lying_header_bomb,
        note="declares a few KiB; inflates past 128 MiB",
    ),
    HostileCase(
        "size_lie_below_caps",
        "size-lie.xlsx",
        "ingestion.corrupt_zip",
        422,
        size_lie_below_caps,
        note="sheet size understated by 100 bytes",
    ),
    HostileCase(
        "cell_count_bomb",
        "cell-bomb.xlsx",
        "ingestion.limit.cells",
        413,
        cell_count_bomb,
        note="1,000,001 non-empty cells",
    ),
    HostileCase(
        "slow_parse_wall_clock",
        "slow-parse.xlsx",
        "ingestion.limit.wall_clock",
        413,
        slow_parse,
        {"wall_clock_budget_s": "0.001"},
        note="200,000 cells under a 1 ms budget",
    ),
    HostileCase(
        "macro_enabled", "macro-enabled.xlsx", "ingestion.unsupported_workbook", 415, macro_enabled
    ),
    HostileCase(
        "rels_outside_package",
        "rels-outside.xlsx",
        "ingestion.malformed_package",
        422,
        rels_outside_package,
    ),
)


def write_hostile(out: Path, names: Sequence[str] = ()) -> list[dict[str, object]]:
    """Write the selected cases (all by default) plus ``cases.json`` with their labels."""
    unknown = set(names) - {case.name for case in CASES}
    if unknown:
        raise ValueError(f"unknown hostile cases: {sorted(unknown)}")
    out.mkdir(parents=True, exist_ok=True)
    chosen = [case for case in CASES if not names or case.name in names]
    for case in chosen:
        (out / case.filename).write_bytes(case.build())
    labels = [case.label() for case in chosen]
    (out / "cases.json").write_text(json.dumps(labels, indent=2, sort_keys=True) + "\n")
    return labels
