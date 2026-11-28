"""The deterministic extractor (SPEC §5.2): rules only, abstaining on ambiguity.

This package imports `doc_extract_eval.domain` and the standard library only.
Its rules were developed on the development dialects A–D, and `rules_sha`
hashes its sources together with the shared general-domain tables of
`domain.lexicon`.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from doc_extract_eval.domain import lexicon
from doc_extract_eval.domain.canonical import canonical_sha256, sha256_hex
from doc_extract_eval.domain.models import LineItem

from .extract import Extraction, SheetAnalysis, extract, separator_of
from .fields import LINE_FIELDS
from .grammar import Clause, Header, ParsedOp, proposal
from .rows import RowClass
from .sections import Section, check
from .signals import row_signals

RULES_VERSION = "1.0.0"
DESCRIPTION_TARGET_JACCARD = Decimal("0.8")

__all__ = [
    "DESCRIPTION_TARGET_JACCARD",
    "LINE_FIELDS",
    "RULES_VERSION",
    "Clause",
    "Extraction",
    "Header",
    "ParsedOp",
    "RowClass",
    "Section",
    "SheetAnalysis",
    "check",
    "extract",
    "proposal",
    "resolve_target",
    "row_signals",
    "rules_sha",
    "separator_of",
]


def rules_sha() -> str:
    """SHA-256 over the rule sources and the shared lexicon tables."""
    here = Path(__file__).parent
    files = {
        f"extraction/deterministic/{path.name}": sha256_hex(path.read_bytes())
        for path in sorted(here.glob("*.py"))
    }
    files["domain/lexicon.py"] = sha256_hex(Path(lexicon.__file__).read_bytes())
    return canonical_sha256({"rules_version": RULES_VERSION, "files": files})


def resolve_target(
    items: Sequence[LineItem],
    *,
    line_no: str | None,
    sku: str | None,
    description: str | None,
) -> LineItem | None:
    """The unique item a target names, or None (SPEC §5.6 Targets).

    A line number or SKU must match exactly one item after normalization. A
    description must reach token-set Jaccard ≥ 0.8 with a unique maximum.
    """
    if line_no is not None:
        wanted = lexicon.norm(line_no)
        hits = [i for i in items if i.line_no is not None and lexicon.norm(i.line_no) == wanted]
        return hits[0] if len(hits) == 1 else None
    if sku is not None:
        wanted = lexicon.norm(sku)
        hits = [i for i in items if i.sku.value is not None and lexicon.norm(i.sku.value) == wanted]
        return hits[0] if len(hits) == 1 else None
    if description is None:
        return None
    scored = sorted(
        (
            (lexicon.jaccard(description, i.description.value), position)
            for position, i in enumerate(items)
            if i.description.value is not None
        ),
        reverse=True,
    )
    if not scored or scored[0][0] < DESCRIPTION_TARGET_JACCARD:
        return None
    if len(scored) > 1 and scored[1][0] == scored[0][0]:
        return None
    return items[scored[0][1]]
