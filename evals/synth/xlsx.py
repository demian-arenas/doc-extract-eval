"""Normalized `.xlsx` writer (SPEC §6.1).

The writer is deterministic: fixed member order, ``ZipInfo.date_time =
(1980, 1, 1, 0, 0, 0)``, ``create_system = 3``, ``external_attr = 0o644 << 16``,
``compresslevel = 6``, and a fixed ``core.xml``. Byte hashes still depend on the
platform's zlib, so manifests record them as advisory only.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterable, Sequence
from xml.sax.saxutils import escape

from doc_extract_eval.domain.a1 import cell_ref
from doc_extract_eval.domain.models import CellIR, SheetIR, WorkbookIR

from .model import PackageModel

ZIP_DATE = (1980, 1, 1, 0, 0, 0)
COMPRESS_LEVEL = 6
PADDING_ROW_WIDTH = 64

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
REL_TYPE = NS_REL
CT_MAIN = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
CT_MACRO_MAIN = "application/vnd.ms-excel.sheet.macroEnabled.main+xml"
XML_DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'

CORE_XML = (
    XML_DECL
    + '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/'
    'core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms='
    '"http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
    "<dc:title>Synthetic procurement package</dc:title>"
    "<dc:creator>doc-extract-eval synthetic generator</dc:creator>"
    '<dcterms:created xsi:type="dcterms:W3CDTF">2026-01-01T00:00:00Z</dcterms:created>'
    '<dcterms:modified xsi:type="dcterms:W3CDTF">2026-01-01T00:00:00Z</dcterms:modified>'
    "</cp:coreProperties>"
)


def attr(value: str) -> str:
    return escape(value, {'"': "&quot;"})


def zip_bytes(parts: Iterable[tuple[str, bytes]]) -> bytes:
    """A ZIP archive of ``parts`` with every non-content header field fixed."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in parts:
            info = zipfile.ZipInfo(name, date_time=ZIP_DATE)
            info.create_system = 3
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data, compresslevel=COMPRESS_LEVEL)
    return buffer.getvalue()


class SharedStrings:
    def __init__(self) -> None:
        self.index: dict[str, int] = {}
        self.count = 0

    def add(self, text: str) -> int:
        self.count += 1
        return self.index.setdefault(text, len(self.index))

    def xml(self) -> bytes:
        items = "".join(f'<si><t xml:space="preserve">{escape(t)}</t></si>' for t in self.index)
        return (
            f'{XML_DECL}<sst xmlns="{NS_MAIN}" count="{self.count}" '
            f'uniqueCount="{len(self.index)}">{items}</sst>'
        ).encode()


class Styles:
    """``cellXfs``: 0 = General, 1 = the padding fill, then one entry per number format."""

    def __init__(self, workbook: WorkbookIR, extra_xfs: int) -> None:
        formats: dict[int, str | None] = {}
        for sheet in workbook.sheets:
            for row in sheet.rows:
                for cell in row.cells:
                    if cell.num_fmt_id:
                        formats.setdefault(cell.num_fmt_id, cell.format_code)
        self.custom = {fid: code for fid, code in formats.items() if fid >= 164}
        self.xf_index = {fid: 2 + i for i, fid in enumerate(sorted(formats))}
        self.extra_xfs = extra_xfs

    def style_of(self, cell: CellIR) -> int:
        return self.xf_index.get(cell.num_fmt_id or 0, 0)

    def xml(self) -> bytes:
        num_fmts = "".join(
            f'<numFmt numFmtId="{fid}" formatCode="{attr(code or "General")}"/>'
            for fid, code in sorted(self.custom.items())
        )
        base = 'fontId="0" fillId="0" borderId="0" xfId="0"'
        xfs = [f'<xf numFmtId="0" {base}/>', '<xf numFmtId="0" fontId="0" fillId="1" borderId="0" '
               'xfId="0" applyFill="1"/>']  # fmt: skip
        xfs += [f'<xf numFmtId="{fid}" {base} applyNumberFormat="1"/>' for fid in self.xf_index]
        xfs += [f'<xf numFmtId="{(i % 4) + 1}" {base}/>' for i in range(self.extra_xfs)]
        return (
            f'{XML_DECL}<styleSheet xmlns="{NS_MAIN}">'
            + (f'<numFmts count="{len(self.custom)}">{num_fmts}</numFmts>' if self.custom else "")
            + '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill></fills>'
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border>'
            "</borders>"
            f'<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>'
            f'</cellStyleXfs><cellXfs count="{len(xfs)}">{"".join(xfs)}</cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
            "</styleSheet>"
        ).encode()


def cell_xml(cell: CellIR, style: int, strings: SharedStrings, empty_v: bool) -> str:
    s = f' s="{style}"' if style else ""
    ref = cell.ref
    if cell.formula is not None:
        formula = f"<f>{escape(cell.formula)}</f>"
        if cell.lexical is None:
            return f'<c r="{ref}"{s}>{formula}{"<v></v>" if empty_v else ""}</c>'
        t = ' t="str"' if cell.kind == "text" else ""
        return f'<c r="{ref}"{s}{t}>{formula}<v>{escape(cell.lexical)}</v></c>'
    assert cell.lexical is not None
    if cell.kind == "text":
        return f'<c r="{ref}"{s} t="s"><v>{strings.add(cell.lexical)}</v></c>'
    if cell.kind == "bool":
        value = "1" if cell.lexical.upper() in {"1", "TRUE"} else "0"
        return f'<c r="{ref}"{s} t="b"><v>{value}</v></c>'
    if cell.kind == "error":
        return f'<c r="{ref}"{s} t="e"><v>{escape(cell.lexical)}</v></c>'
    return f'<c r="{ref}"{s}><v>{cell.lexical}</v></c>'


def padding_rows(first_row: int, count: int) -> Iterable[str]:
    """``count`` styled empty cells (``<c r s/>``) in rows after the data."""
    row = first_row
    while count > 0:
        width = min(count, PADDING_ROW_WIDTH)
        cells = "".join(f'<c r="{cell_ref(row, col)}" s="1"/>' for col in range(1, width + 1))
        yield f'<row r="{row}">{cells}</row>'
        count -= width
        row += 1


def sheet_xml(
    sheet: SheetIR, styles: Styles, strings: SharedStrings, empty_v: frozenset[tuple[str, str]]
) -> bytes:
    parts = [f'{XML_DECL}<worksheet xmlns="{NS_MAIN}" xmlns:r="{NS_REL}">']
    if sheet.declared_dimension is not None:
        parts.append(f'<dimension ref="{sheet.declared_dimension}"/>')
    parts.append("<sheetData>")
    last = 0
    for row in sheet.rows:
        hidden = ' hidden="1"' if row.hidden else ""
        cells = "".join(
            cell_xml(c, styles.style_of(c), strings, (sheet.name, c.ref) in empty_v)
            for c in row.cells
        )
        parts.append(f'<row r="{row.index}"{hidden}>{cells}</row>')
        last = row.index
    parts.extend(padding_rows(last + 1, sheet.styled_empty_cells))
    parts.append("</sheetData>")
    if sheet.merged_ranges:
        merged = "".join(f'<mergeCell ref="{ref}"/>' for ref in sheet.merged_ranges)
        parts.append(f'<mergeCells count="{len(sheet.merged_ranges)}">{merged}</mergeCells>')
    parts.append("</worksheet>")
    return "".join(parts).encode()


def comments_xml(sheet: SheetIR, author: str = "Vendor") -> bytes | None:
    commented = [c for row in sheet.rows for c in row.cells if c.comment is not None]
    if not commented:
        return None
    entries = "".join(
        f'<comment ref="{c.ref}" authorId="0"><text><t xml:space="preserve">'
        f"{escape(c.comment or '')}</t></text></comment>"
        for c in commented
    )
    return (
        f'{XML_DECL}<comments xmlns="{NS_MAIN}"><authors><author>{escape(author)}</author>'
        f"</authors><commentList>{entries}</commentList></comments>"
    ).encode()


def rels_xml(relationships: Sequence[tuple[str, str, str]]) -> bytes:
    body = "".join(
        f'<Relationship Id="{rid}" Type="{rtype}" Target="{attr(target)}"/>'
        for rid, rtype, target in relationships
    )
    return f'{XML_DECL}<Relationships xmlns="{NS_PKG_REL}">{body}</Relationships>'.encode()


def workbook_parts(
    workbook: WorkbookIR,
    *,
    empty_v: frozenset[tuple[str, str]] = frozenset(),
    extra_xfs: int = 0,
    main_content_type: str = CT_MAIN,
    sheet_target_prefix: str = "worksheets/",
) -> list[tuple[str, bytes]]:
    """Every OOXML part of ``workbook`` in a fixed order."""
    styles = Styles(workbook, extra_xfs)
    strings = SharedStrings()
    sheet_parts: list[tuple[str, bytes]] = []
    comment_parts: list[tuple[str, bytes]] = []
    overrides = [("/xl/workbook.xml", main_content_type)]
    for n, sheet in enumerate(workbook.sheets, start=1):
        sheet_parts.append(
            (f"xl/worksheets/sheet{n}.xml", sheet_xml(sheet, styles, strings, empty_v))
        )
        overrides.append(
            (
                f"/xl/worksheets/sheet{n}.xml",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml",
            )
        )
        comments = comments_xml(sheet)
        if comments is not None:
            comment_parts.append((f"xl/comments{n}.xml", comments))
            comment_parts.append(
                (
                    f"xl/worksheets/_rels/sheet{n}.xml.rels",
                    rels_xml([("rId1", f"{REL_TYPE}/comments", f"../comments{n}.xml")]),
                )
            )
            overrides.append(
                (
                    f"/xl/comments{n}.xml",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.comments+xml",
                )
            )
    overrides += [
        (
            "/xl/styles.xml",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml",
        ),
        (
            "/xl/sharedStrings.xml",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml",
        ),
        ("/docProps/core.xml", "application/vnd.openxmlformats-package.core-properties+xml"),
    ]
    content_types = (
        f'{XML_DECL}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
        'relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
        + "".join(f'<Override PartName="{p}" ContentType="{ct}"/>' for p, ct in overrides)
        + "</Types>"
    ).encode()
    root_rels = rels_xml(
        [
            ("rId1", f"{REL_TYPE}/officeDocument", "xl/workbook.xml"),
            (
                "rId2",
                "http://schemas.openxmlformats.org/package/2006/relationships/metadata/"
                "core-properties",
                "docProps/core.xml",
            ),
        ]
    )
    sheets = "".join(
        f'<sheet name="{attr(sheet.name)}" sheetId="{n}"'
        + (f' state="{sheet.state}"' if sheet.state != "visible" else "")
        + f' r:id="rId{n}"/>'
        for n, sheet in enumerate(workbook.sheets, start=1)
    )
    workbook_pr = '<workbookPr date1904="1"/>' if workbook.date1904 else "<workbookPr/>"
    workbook_xml = (
        f'{XML_DECL}<workbook xmlns="{NS_MAIN}" xmlns:r="{NS_REL}">{workbook_pr}'
        f"<sheets>{sheets}</sheets></workbook>"
    ).encode()
    count = len(workbook.sheets)
    workbook_rels = rels_xml(
        [
            (f"rId{n}", f"{REL_TYPE}/worksheet", f"{sheet_target_prefix}sheet{n}.xml")
            for n in range(1, count + 1)
        ]
        + [
            (f"rId{count + 1}", f"{REL_TYPE}/styles", "styles.xml"),
            (f"rId{count + 2}", f"{REL_TYPE}/sharedStrings", "sharedStrings.xml"),
        ]
    )
    shared = strings.xml()  # after every sheet has registered its strings
    return [
        ("[Content_Types].xml", content_types),
        ("_rels/.rels", root_rels),
        ("docProps/core.xml", CORE_XML.encode()),
        ("xl/workbook.xml", workbook_xml),
        ("xl/_rels/workbook.xml.rels", workbook_rels),
        ("xl/styles.xml", styles.xml()),
        ("xl/sharedStrings.xml", shared),
        *sheet_parts,
        *comment_parts,
    ]


def write_xlsx(model: PackageModel) -> bytes:
    return zip_bytes(
        workbook_parts(model.workbook, empty_v=model.empty_v, extra_xfs=model.extra_xfs)
    )
