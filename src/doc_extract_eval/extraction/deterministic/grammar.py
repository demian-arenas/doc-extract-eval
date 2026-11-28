"""The amendment grammar (SPEC §5.2): addendum headers, op sentences, mentions, commercial clauses.

Each addendum's header names its revision (``Revision 6``, ``Addendum No. 2``,
``Change note 4``, ``# Change notice CN 4``) and its effective date (ISO,
``DD.MM.YYYY``, ``D Month YYYY``, or ``Month D, YYYY``). Every other sentence
is matched whole against the op forms of the development dialects; a match
becomes a deterministic `AmendmentProposal` whose operand is read from a
narrow span over its literal, the same span the amended field later cites.
A sentence that is commercial (a percent, a money amount, or a commercial
lexicon term) and does not parse stays unconsumed for the gate's tier 3.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from doc_extract_eval.domain import lexicon as nz
from doc_extract_eval.domain.enums import AmendmentOp
from doc_extract_eval.domain.models import (
    AmendmentProposal,
    DiscountMode,
    SpanRef,
    TextDocIR,
    proposal_id_for,
)

from .vocabulary import COMMERCIAL_TERMS

_MONTHS = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)  # fmt: skip
_MONTH = "|".join(_MONTHS)
_REVISION = re.compile(
    r"^\s*#*\s*(?:revision|rev\.?|addendum|amendment|change\s+note|change\s+notice|"
    r"variation|notice)\b(?P<rest>[^\n]*)",
    re.IGNORECASE,
)
_DATE_LABEL = re.compile(
    r"^\s*(?:effective\s+date|effective|dated|date|valid\s+from|issued)\b", re.IGNORECASE
)
_ISO = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_DMY = re.compile(r"(?<![\d.])(\d{1,2})\.(\d{1,2})\.(\d{4})(?!\d)")
_D_MONTH_Y = re.compile(rf"(?<!\d)(\d{{1,2}})\s+({_MONTH})\s+(\d{{4}})(?!\d)", re.IGNORECASE)
_MONTH_D_Y = re.compile(rf"\b({_MONTH})\s+(\d{{1,2}}),?\s+(\d{{4}})(?!\d)", re.IGNORECASE)
_INTEGER = re.compile(r"\d+")


def _date(text: str) -> date | None:
    try:
        if m := _ISO.search(text):
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if m := _DMY.search(text):
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        if m := _D_MONTH_Y.search(text):
            return date(int(m.group(3)), _MONTHS.index(m.group(2).lower()) + 1, int(m.group(1)))
        if m := _MONTH_D_Y.search(text):
            return date(int(m.group(3)), _MONTHS.index(m.group(1).lower()) + 1, int(m.group(2)))
    except ValueError:
        return None
    return None


@dataclass(frozen=True)
class Header:
    """An addendum's revision number and effective date, and which sentences state them."""

    revision_num: int | None
    effective_date: date | None
    sentences: frozenset[int]


def parse_header(doc: TextDocIR) -> Header:
    """Read the header from the leading sentences that name a revision or a date."""
    revision: int | None = None
    effective: date | None = None
    header: set[int] = set()
    for position, span in enumerate(doc.sentences[:3]):
        text = doc.text[span.start : span.end]
        found = False
        for line in text.split("\n"):
            if revision is None and (m := _REVISION.match(line)):
                numbers = _INTEGER.findall(m.group("rest"))
                revision = int(numbers[0]) if numbers else None
                found = True
            elif _DATE_LABEL.match(line) and (when := _date(line)) is not None:
                effective = effective or when
                found = True
        if not found:
            break
        header.add(position)
    return Header(revision, effective, frozenset(header))


# --- Op sentences -------------------------------------------------------------------------------

_DASH = r"\s*[–—-]\s*"
_NUM = r"\d(?:[\d.,]*\d)?"
_SKU = r"[A-Za-z0-9](?:[A-Za-z0-9/.\-]*[A-Za-z0-9])?"
_LINE_TARGET = (
    r"(?:pos\.?|position|item|line|cn\s+item)\s+(?P<line>\d+)"
    rf"(?:\s*:\s*ref\s+(?P<ref>{_SKU}))?"
)
_DESC_TARGET = r"the\s+(?P<desc>[^–—:()]+?)"
_TARGET = rf"(?:{_LINE_TARGET}|{_DESC_TARGET})"
_JOIN = rf"(?:{_DASH}|\s*:\s*|\s+)"
_NEW = rf"(?P<new>{_SKU})\s*\((?P<newdesc>[^()]+)\)"
_BODIES: tuple[tuple[AmendmentOp, str], ...] = (
    (
        AmendmentOp.SET_QUANTITY,
        rf"(?:new\s+quantity|quantity\s+(?:changed|revised|amended|set)\s+to)\s+(?P<num>{_NUM})",
    ),
    (
        AmendmentOp.DELETE_LINE,
        r"(?:is\s+)?(?:cancelled|canceled|deleted|withdrawn|omitted|line\s+withdrawn|"
        r"removed(?:\s+from\s+the\s+(?:offer|quotation|order))?)",
    ),
    (AmendmentOp.SUBSTITUTE_ITEM, rf"replace\s+(?P<old>{_SKU})\s+with\s+{_NEW}"),
    (AmendmentOp.SUBSTITUTE_ITEM, rf"is\s+replaced\s+by\s+{_NEW}"),
    (AmendmentOp.SUBSTITUTE_ITEM, rf"article\s+(?P<old>{_SKU})\s+is\s+exchanged\s+for\s+{_NEW}"),
    (AmendmentOp.SUBSTITUTE_ITEM, rf"substitute\s+{_NEW}"),
    (
        AmendmentOp.APPLY_DISCOUNT,
        r"(?:an?\s+)?(?:additional\s+|further\s+)?discount\s+(?:of\s+)?"
        r"(?P<pct>\d+(?:[.,]\d+)?\s?%)"
        r"(?:\s+(?:on\s+the\s+unit\s+price|is\s+granted(?:\s+in\s+lieu\s+of\s+the\s+previous\s+discount)?|"
        r"replaces\s+the\s+previous\s+discount|instead\s+of\s+the\s+previous\s+discount|"
        r"supersedes\s+the\s+(?:earlier|previous)\s+discount))?",
    ),
    (
        AmendmentOp.SET_EXTENDED_PRICE,
        r"(?:line\s+total\s+fixed\s+at|amount\s+amended\s+to|total\s+price\s+set\s+to|"
        rf"total\s+amended\s+to|line\s+total\s+(?:changed|amended|set)\s+to)\s+(?P<num>{_NUM})",
    ),
)
_OPS = tuple(
    (op, re.compile(rf"{_TARGET}{_JOIN}{body}\s*\.?\s*", re.IGNORECASE)) for op, body in _BODIES
)


@dataclass(frozen=True)
class Clause:
    """One addendum sentence and how the grammar classifies it."""

    doc_id: str
    index: int  # sentence index within its document
    span: SpanRef
    text: str
    header: bool
    commercial: bool


@dataclass(frozen=True)
class ParsedOp:
    """A sentence the grammar parsed, with the narrow spans its amended fields cite."""

    clause: Clause
    proposal: AmendmentProposal
    expected_sku: str | None  # the SKU the sentence names for its target (``Ref``, ``replace OLD``)
    operand_span: SpanRef | None
    new_description: str | None
    new_description_span: SpanRef | None

    @property
    def op(self) -> AmendmentOp:
        return self.proposal.op


def _sub_span(clause: Clause, match: re.Match[str], group: str) -> SpanRef:
    return SpanRef(
        doc_id=clause.doc_id,
        page=clause.span.page,
        start=clause.span.start + match.start(group),
        end=clause.span.start + match.end(group),
    )


def proposal(
    *,
    source: str,
    doc_id: str,
    evidence: Sequence[Any],
    target: tuple[str | None, str | None, str | None],
    op: AmendmentOp,
    operand: Decimal | str | None,
    discount_mode: DiscountMode | None,
    header: Header,
) -> AmendmentProposal:
    data: dict[str, Any] = {
        "source": source,
        "addendum_doc_id": doc_id,
        "evidence": tuple(evidence),
        "target_line_no": target[0],
        "target_sku": target[1],
        "target_description_quote": target[2],
        "op": op,
        "operand": operand,
        "discount_mode": discount_mode,
        "effective_date": header.effective_date,
        "revision_num": header.revision_num,
        "status": "proposed",
        "reject_reason": None,
    }
    draft = AmendmentProposal.model_construct(proposal_id="0" * 16, **data)
    return AmendmentProposal.model_validate({**data, "proposal_id": proposal_id_for(draft)})


def _single(values: Sequence[Any]) -> Any:
    return values[0] if len(values) == 1 else None


def parse_op(clause: Clause, header: Header) -> ParsedOp | None:
    """The op of a whole sentence, or None if no dialect form matches it exactly."""
    for op, pattern in _OPS:
        m = pattern.fullmatch(clause.text)
        if m is None:
            continue
        groups = m.groupdict()
        line, desc = groups.get("line"), groups.get("desc")
        target = (line, None, " ".join(desc.split()) if desc and not line else None)
        operand: Decimal | str | None = None
        operand_span: SpanRef | None = None
        new_description = new_description_span = None
        mode: DiscountMode | None = None
        if op in (AmendmentOp.SET_QUANTITY, AmendmentOp.SET_EXTENDED_PRICE):
            operand_span = _sub_span(clause, m, "num")
            operand = _single(nz.clause_numbers(m.group("num")))
            if operand is None or operand not in nz.clause_numbers(clause.text):
                return None
        elif op is AmendmentOp.APPLY_DISCOUNT:
            percent: Decimal | None = _single(nz.clause_percents(clause.text))
            if percent is None or not Decimal(0) < percent < Decimal(100):
                return None
            operand = percent
            mode = "superseding" if nz.has_superseding_cue(clause.text) else "cumulative"
        elif op is AmendmentOp.SUBSTITUTE_ITEM:
            operand = m.group("new")
            operand_span = _sub_span(clause, m, "new")
            new_description = " ".join(m.group("newdesc").split())
            new_description_span = _sub_span(clause, m, "newdesc")
        built = proposal(
            source="deterministic",
            doc_id=clause.doc_id,
            evidence=(clause.span,),
            target=target,
            op=op,
            operand=operand,
            discount_mode=mode,
            header=header,
        )
        return ParsedOp(
            clause=clause,
            proposal=built,
            expected_sku=groups.get("ref") or groups.get("old"),
            operand_span=operand_span,
            new_description=new_description,
            new_description_span=new_description_span,
        )
    return None


# --- Commercial classification and mentions -----------------------------------------------------

_MONEY = re.compile(r"(?<![\d.,])\d{1,3}(?:[.,]\d{3})*[.,]\d{2}(?!\d|[.,]\d)")
_LINE_MENTION = re.compile(
    r"(?<![a-z0-9])(?:pos\.?|position|item|line|cn\s+item)\s+(\d+)(?![\d])", re.IGNORECASE
)


def is_commercial(text: str) -> bool:
    """A percent, a money amount, or a commercial lexicon term (SPEC §5.3 tier 3)."""
    if nz.clause_percents(text) or nz.currency_tokens(nz.norm(text)):
        return True
    if _MONEY.search(nz.mask_clause(text)):
        return True
    return any(nz.token_aligned(term, text) for term in COMMERCIAL_TERMS)


def line_mentions(text: str) -> tuple[str, ...]:
    return tuple(m.group(1) for m in _LINE_MENTION.finditer(text))


def sku_mentions(text: str, skus: Sequence[str]) -> tuple[str, ...]:
    return tuple(sku for sku in skus if nz.token_aligned(sku, text))


def clauses(doc: TextDocIR, header: Header) -> tuple[Clause, ...]:
    out = []
    for index, span in enumerate(doc.sentences):
        text = doc.text[span.start : span.end]
        is_header = index in header.sentences
        out.append(
            Clause(
                doc_id=doc.doc_id,
                index=index,
                span=span,
                text=text,
                header=is_header,
                commercial=not is_header and is_commercial(text),
            )
        )
    return tuple(out)
