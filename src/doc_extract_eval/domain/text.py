"""Text normalization and deterministic sentence segmentation (SPEC §4.3).

These live in `domain/` so the generator can build text IRs before ingestion
exists, and so ingestion reuses exactly the same rules.

Segmentation rules, applied to normalized text:

- A blank line (empty or whitespace only) ends the current sentence.
- A line that starts with a list bullet (``-``, ``*``, ``+``, ``•``, or an
  ordered marker such as ``1.`` or ``2)``, followed by a space) ends the current
  sentence and starts a new one after the marker.
- ``;``, ``!``, and ``?`` end a sentence when followed by whitespace or the end
  of the text.
- ``.`` ends a sentence when followed by whitespace or the end of the text,
  unless the next non-space character on the same line is a digit or a
  lowercase letter. So ``12.50``, ``No. 3``, ``Pos. 4``, and ``e.g. this`` never
  split.

Every span is trimmed of surrounding whitespace, and empty spans are dropped.
Single line breaks inside a paragraph do not end a sentence.
"""

from __future__ import annotations

import re
import unicodedata

from .models import SpanRef

_BULLET = re.compile(r"[ \t]*(?:[-*+•]|[0-9]{1,3}[.)])[ \t]+")
_HARD_TERMINATORS = frozenset(";!?")


def normalize_text(text: str) -> str:
    """NFC-normalize and convert CRLF and lone CR line endings to LF."""
    return unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))


def _dot_ends_sentence(line: str, index: int) -> bool:
    rest = line[index + 1 :]
    if rest and not rest[0].isspace():
        return False
    following = rest.lstrip(" \t")
    return not following or not (following[0].isdigit() or following[0].islower())


def segment_sentences(doc_id: str, text: str) -> tuple[SpanRef, ...]:
    """Split normalized ``text`` into sentence spans with document-wide offsets."""
    spans: list[SpanRef] = []
    start: int | None = None

    def close(end: int) -> None:
        nonlocal start
        if start is None:
            return
        lo, hi = start, end
        while lo < hi and text[lo].isspace():
            lo += 1
        while hi > lo and text[hi - 1].isspace():
            hi -= 1
        if lo < hi:
            spans.append(SpanRef(doc_id=doc_id, start=lo, end=hi))
        start = None

    offset = 0
    for line in text.split("\n"):
        line_start = offset
        offset += len(line) + 1
        if not line.strip():
            close(line_start)
            continue
        content = 0
        bullet = _BULLET.match(line)
        if bullet is not None:
            close(line_start)
            content = bullet.end()
        if start is None:
            start = line_start + content
        for index in range(content, len(line)):
            char = line[index]
            if char in _HARD_TERMINATORS:
                ends = index + 1 == len(line) or line[index + 1].isspace()
            elif char == ".":
                ends = _dot_ends_sentence(line, index)
            else:
                continue
            if ends:
                close(line_start + index + 1)
                start = line_start + index + 1
    close(len(text))
    return tuple(spans)
