"""Bounded XML event streams over untrusted parts.

Each part is checked before the parser sees it. The prolog sniff rejects any
``<!DOCTYPE`` or other markup declaration, which is the only place a DTD or an
``<!ENTITY>`` can legally appear, so entity expansion never runs. Parsing uses
`xml.etree.ElementTree.XMLPullParser`, and every consumer removes each element
from its parent once it has ended, so a part's resident tree is its current
element path plus the record being read. Nesting depth and the size of a
single record are capped as well.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Collection, Iterator
from typing import Protocol, cast

from .errors import ForbiddenDTDError, MalformedXMLError

FEED_CHUNK = 16 * 1024
MAX_PROLOG_BYTES = 64 * 1024
MAX_DEPTH = 64
MAX_RECORD_ELEMENTS = 65_536

Event = tuple[str, ET.Element]


class Readable(Protocol):
    def read(self, size: int = -1, /) -> bytes: ...


def local(tag: str) -> str:
    """The local name of a ``{namespace}name`` tag."""
    return tag.rpartition("}")[2]


def namespace(tag: str) -> str:
    """The ``{namespace}`` prefix of a tag, or ``""``."""
    return tag[: tag.index("}") + 1] if tag.startswith("{") else ""


def _prolog_end(data: bytes, part: str) -> int | None:
    """Offset of the root element's ``<`` once the prolog is complete; None while more is needed.

    Raises on a markup declaration (``<!DOCTYPE``, ``<!ENTITY``, ...), on
    UTF-16 or UTF-32 input, which the sniff cannot read, and on a NUL byte.
    """
    if data.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in data[:MAX_PROLOG_BYTES]:
        raise MalformedXMLError(
            f"{part}: only UTF-8 XML is supported", part=part, reason="encoding"
        )
    at = 3 if data.startswith(b"\xef\xbb\xbf") else 0
    while True:
        while at < len(data) and data[at] in b" \t\r\n":
            at += 1
        if at >= len(data):
            return None
        if data[at] != ord("<"):
            return at  # not markup: the parser reports the error
        if data.startswith(b"<?", at):
            close = data.find(b"?>", at + 2)
        elif data.startswith(b"<!--", at):
            close = data.find(b"-->", at + 4)
        elif len(data) - at < 4 and b"<!--".startswith(data[at:]):
            return None
        elif data.startswith(b"<!", at):
            raise ForbiddenDTDError(f"{part}: DTD or entity declaration", part=part)
        elif len(data) - at < 2:
            return None
        else:
            return at
        if close < 0:
            return None
        at = close + 2 if data[close] == ord("?") else close + 3


def _sniffed(stream: Readable, part: str) -> bytes:
    """Read until the prolog is complete and return every byte read so far."""
    data = b""
    while True:
        chunk = stream.read(FEED_CHUNK)
        data += chunk
        end = _prolog_end(data, part)
        if end is not None or not chunk:
            return data
        if len(data) > MAX_PROLOG_BYTES:
            raise MalformedXMLError(
                f"{part}: XML prolog is longer than {MAX_PROLOG_BYTES} bytes",
                part=part,
                reason="prolog",
            )


def iter_events(stream: Readable, part: str) -> Iterator[Event]:
    """``start`` and ``end`` events of one part; parse failures become `MalformedXMLError`."""
    parser: ET.XMLPullParser[ET.Element] = ET.XMLPullParser(("start", "end"))

    def drain() -> Iterator[Event]:
        return cast(Iterator[Event], parser.read_events())

    try:
        parser.feed(_sniffed(stream, part))
        yield from drain()
        while chunk := stream.read(FEED_CHUNK):
            parser.feed(chunk)
            yield from drain()
        parser.close()
        yield from drain()
    except ET.ParseError as error:
        line, column = error.position
        raise MalformedXMLError(
            f"{part}: XML does not parse at line {line}, column {column}",
            part=part,
            line=line,
            column=column,
        ) from None
    except (LookupError, ValueError):  # an XML declaration naming an unsupported encoding
        raise MalformedXMLError(
            f"{part}: unsupported XML encoding", part=part, reason="encoding"
        ) from None


def records(
    stream: Readable, part: str, wanted: Collection[tuple[str, str]], root: str | None = None
) -> Iterator[tuple[str, ET.Element]]:
    """Each complete element whose (parent, local name) pair is in ``wanted``, with its parent.

    A yielded record keeps its descendants; everything else is dropped as it
    ends. ``root`` names the required local name of the document element.
    """
    stack: list[ET.Element] = []
    names: list[str] = []
    hold = -1  # stack depth of the record being read, or -1
    held = 0
    for event, elem in iter_events(stream, part):
        if event == "start":
            name = local(elem.tag)
            depth = len(stack)
            if depth >= MAX_DEPTH:
                raise MalformedXMLError(f"{part}: nesting is too deep", part=part, reason="depth")
            if not depth and root is not None and name != root:
                raise MalformedXMLError(
                    f"{part}: document element is not <{root}>", part=part, reason="root"
                )
            if hold >= 0:
                held += 1
                if held > MAX_RECORD_ELEMENTS:
                    raise MalformedXMLError(
                        f"{part}: an element is too large", part=part, reason="record_size"
                    )
            elif depth and (names[-1], name) in wanted:
                hold, held = depth, 0
            stack.append(elem)
            names.append(name)
            continue
        stack.pop()
        names.pop()
        depth = len(stack)
        if hold >= 0 and depth > hold:
            continue
        if depth == hold:
            hold = -1
            yield names[-1], elem
        if stack:
            stack[-1].remove(elem)


def rich_text(elem: ET.Element) -> str:
    """Text of an ``<si>``, ``<is>``, or comment ``<text>``: ``t`` and ``r/t``, never ``rPh``."""
    parts: list[str] = []
    for child in elem:
        name = local(child.tag)
        if name == "t":
            parts.append(child.text or "")
        elif name == "r":
            parts.extend(sub.text or "" for sub in child if local(sub.tag) == "t")
    return "".join(parts)
