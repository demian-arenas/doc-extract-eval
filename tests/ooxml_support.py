"""Hand-built `.xlsx` packages and ZIP header surgery for scanner tests.

`xlsx` writes a minimal, valid package around the given sheet XML; ``parts``
replaces or (with None) removes any part, so one test can break exactly one
thing. `patch_member` rewrites a header field of one member in both its local
and its central-directory header.
"""

from __future__ import annotations

import io
import struct
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from doc_extract_eval.domain.models import DocumentIR
from doc_extract_eval.ingestion import IngestionLimits, InputFile, ingest_package
from evals.synth.xlsx import CT_MAIN, NS_MAIN, NS_PKG_REL, NS_REL, XML_DECL

REL = NS_REL
SHEET_CT = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"


def worksheet(rows: str, *, head: str = "", tail: str = "") -> str:
    """A worksheet part whose ``sheetData`` holds ``rows``."""
    return (
        f'{XML_DECL}<worksheet xmlns="{NS_MAIN}" xmlns:r="{NS_REL}">{head}'
        f"<sheetData>{rows}</sheetData>{tail}</worksheet>"
    )


def rels(*entries: tuple[str, str, str], external: Sequence[str] = ()) -> str:
    body = "".join(
        f'<Relationship Id="{rid}" Type="{REL}/{rtype}" Target="{escape(target)}"'
        + (' TargetMode="External"' if rid in external else "")
        + "/>"
        for rid, rtype, target in entries
    )
    return f'{XML_DECL}<Relationships xmlns="{NS_PKG_REL}">{body}</Relationships>'


def comments(entries: Mapping[str, str]) -> str:
    body = "".join(
        f'<comment ref="{ref}" authorId="0"><text><r><t>Reviewer:</t></r>'
        f'<r><t xml:space="preserve"> {escape(text)}</t></r></text></comment>'
        for ref, text in entries.items()
    )
    return (
        f'{XML_DECL}<comments xmlns="{NS_MAIN}"><authors><author>QA</author></authors>'
        f"<commentList>{body}</commentList></comments>"
    )


@dataclass
class Sheet:
    name: str
    xml: str
    state: str | None = None
    comments: Mapping[str, str] = field(default_factory=dict)


def xlsx(
    sheets: Sequence[Sheet],
    *,
    styles: str | None = None,
    strings: Sequence[str] | str | None = None,
    workbook_pr: str = "<workbookPr/>",
    main_content_type: str = CT_MAIN,
    parts: Mapping[str, str | bytes | None] | None = None,
) -> bytes:
    """A package of ``sheets``; ``strings`` is a list of plain items or a raw ``sst`` part."""
    files: dict[str, str | bytes] = {}
    overrides = [("/xl/workbook.xml", main_content_type)]
    workbook_rels: list[tuple[str, str, str]] = []
    entries = []
    for n, sheet in enumerate(sheets, start=1):
        files[f"xl/worksheets/sheet{n}.xml"] = sheet.xml
        overrides.append((f"/xl/worksheets/sheet{n}.xml", SHEET_CT))
        workbook_rels.append((f"rId{n}", "worksheet", f"worksheets/sheet{n}.xml"))
        state = f' state="{sheet.state}"' if sheet.state else ""
        entries.append(f'<sheet name="{escape(sheet.name)}" sheetId="{n}"{state} r:id="rId{n}"/>')
        if sheet.comments:
            files[f"xl/comments{n}.xml"] = comments(sheet.comments)
            files[f"xl/worksheets/_rels/sheet{n}.xml.rels"] = rels(
                ("rId1", "comments", f"../comments{n}.xml")
            )
    if styles is not None:
        files["xl/styles.xml"] = (
            styles if styles.startswith("<?xml") else
            f'{XML_DECL}<styleSheet xmlns="{NS_MAIN}">{styles}</styleSheet>'
        )  # fmt: skip
        workbook_rels.append(("rIdS", "styles", "styles.xml"))
    if strings is not None:
        if isinstance(strings, str):
            files["xl/sharedStrings.xml"] = strings
        else:
            items = "".join(f"<si><t>{escape(s)}</t></si>" for s in strings)
            files["xl/sharedStrings.xml"] = f'{XML_DECL}<sst xmlns="{NS_MAIN}">{items}</sst>'
        workbook_rels.append(("rIdT", "sharedStrings", "sharedStrings.xml"))
    files["xl/workbook.xml"] = (
        f'{XML_DECL}<workbook xmlns="{NS_MAIN}" xmlns:r="{NS_REL}">{workbook_pr}'
        f"<sheets>{''.join(entries)}</sheets></workbook>"
    )
    files["xl/_rels/workbook.xml.rels"] = rels(*workbook_rels)
    files["_rels/.rels"] = rels(("rId1", "officeDocument", "xl/workbook.xml"))
    files["[Content_Types].xml"] = (
        f'{XML_DECL}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
        'relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
        + "".join(f'<Override PartName="{p}" ContentType="{ct}"/>' for p, ct in overrides)
        + "</Types>"
    )
    for name, data in (parts or {}).items():
        if data is None:
            files.pop(name, None)
        else:
            files[name] = data
    first = ("[Content_Types].xml", "_rels/.rels")
    order = [*first, *sorted(set(files) - set(first))]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in order:
            if name in files:
                data = files[name]
                archive.writestr(name, data.encode() if isinstance(data, str) else data)
    return buffer.getvalue()


def one_sheet(rows: str, **options: object) -> bytes:
    return xlsx([Sheet("Quote", worksheet(rows))], **options)  # type: ignore[arg-type]


def ingest(
    data: bytes, limits: IngestionLimits | None = None, name: str = "quote.xlsx"
) -> DocumentIR:
    return ingest_package([InputFile(name, data)], limits or IngestionLimits())


# --- ZIP header surgery ------------------------------------------------------------------

LOCAL_FIELDS = {"flags": (6, "<H"), "method": (8, "<H"), "crc": (14, "<L"), "size": (22, "<L")}
CENTRAL_FIELDS = {"flags": (8, "<H"), "method": (10, "<H"), "crc": (16, "<L"), "size": (24, "<L")}


def patch_member(data: bytes, name: str, field_name: str, value: int) -> bytes:
    """Set one header field of member ``name`` in both its local and central headers."""
    out = bytearray(data)
    info = zipfile.ZipFile(io.BytesIO(data)).getinfo(name)
    offset, fmt = LOCAL_FIELDS[field_name]
    struct.pack_into(fmt, out, info.header_offset + offset, value)
    encoded = name.encode()
    at = data.find(b"PK\x01\x02")
    while at >= 0:
        name_len = struct.unpack_from("<H", data, at + 28)[0]
        if data[at + 46 : at + 46 + name_len] == encoded:
            offset, fmt = CENTRAL_FIELDS[field_name]
            struct.pack_into(fmt, out, at + offset, value)
            return bytes(out)
        at = data.find(b"PK\x01\x02", at + 46)
    raise KeyError(name)
