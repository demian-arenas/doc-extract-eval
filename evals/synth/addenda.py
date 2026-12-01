"""Commercial addenda: per-dialect clause grammar, dates, and revision tokens (SPEC §6.1).

Every amendment clause is exactly one segmented sentence (§4.3); the renderer
asserts it, so gold spans and the scanner's sentence spans always agree.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from doc_extract_eval.domain.canonical import decimal_str
from doc_extract_eval.domain.enums import AmendmentOp
from doc_extract_eval.domain.models import DiscountMode, SpanRef, TextDocIR

from .amend import GoldOp, Scenario, TargetKind
from .gold import Dialect
from .model import make_text
from .rng import Draws
from .vocab import BOILERPLATE

Op = AmendmentOp
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")  # fmt: skip


@dataclass(frozen=True)
class AddendumStyle:
    doc_ids: tuple[str, str]
    bullets: bool
    revisions: bool
    header: str  # placeholders: {rev}, {iso}, {long}, {dotted}
    line: str  # target phrases: {n}, {sku}, {desc}
    sku: str
    description: str
    templates: dict[str, str]
    decimal_comma: bool = False


_STANDARD = {
    "qty": "{t} – new quantity {q}.",
    "delete": "{t} is cancelled.",
    "substitute": "{t} – replace {old} with {new} ({newdesc}).",
    "discount": "{t} – discount of {pct}% on the unit price.",
    "discount_superseding": "{t} – a discount of {pct}% replaces the previous discount.",
    "extended": "{t} – line total fixed at {amount}.",
}

ADDENDA: dict[Dialect, AddendumStyle] = {
    "A": AddendumStyle(
        doc_ids=("revision-1.txt", "revision-2.txt"),
        bullets=False,
        revisions=True,
        header="Revision {rev}\nEffective date: {iso}",
        line="Pos. {n}",
        sku="Part {sku}",
        description="The {desc}",
        templates=_STANDARD,
    ),
    "B": AddendumStyle(
        doc_ids=("addendum-1.txt", "addendum-2.txt"),
        bullets=False,
        revisions=True,
        header="Addendum No. {rev}\nDated {long}",
        line="Item {n}",
        sku="Catalog number {sku}",
        description="The {desc}",
        templates={
            "qty": "{t}: quantity changed to {q}.",
            "delete": "{t} is deleted.",
            "substitute": "{t} is replaced by {new} ({newdesc}).",
            "discount": "{t}: a discount of {pct}% is granted.",
            "discount_superseding": "{t}: a discount of {pct}% is granted in lieu of the "
            "previous discount.",
            "extended": "{t}: amount amended to {amount}.",
        },
    ),
    "C": AddendumStyle(
        doc_ids=("change-note-1.txt", "change-note-2.txt"),
        bullets=False,
        revisions=True,
        header="Change note {rev}\nValid from {dotted}",
        line="Line {n}",
        sku="Article {sku}",
        description="The {desc}",
        templates={
            "qty": "{t}: new quantity {q}.",
            "delete": "{t} is removed from the offer.",
            "substitute": "{t}: article {old} is exchanged for {new} ({newdesc}).",
            "discount": "{t}: additional discount {pct} %.",
            "discount_superseding": "{t}: discount {pct} % instead of the previous discount.",
            "extended": "{t}: total price set to {amount}.",
        },
        decimal_comma=True,
    ),
    "D": AddendumStyle(
        doc_ids=("amendment-1.md", "amendment-2.md"),
        bullets=True,
        revisions=True,
        header="# Change notice CN {rev}\n\nDate: {iso}",
        line="CN item {n}: Ref {sku}",
        sku="Ref {sku}",
        description="The {desc}",
        templates={
            "qty": "{t} – quantity revised to {q}",
            "delete": "{t} – line withdrawn",
            "substitute": "{t} – substitute {new} ({newdesc})",
            "discount": "{t} – further discount {pct}%",
            "discount_superseding": "{t} – discount {pct}% supersedes the earlier discount",
            "extended": "{t} – total amended to {amount}",
        },
    ),
    "E": AddendumStyle(
        doc_ids=("change-notice-1.txt", "change-notice-2.txt"),
        bullets=False,
        revisions=False,
        header="Change notice\nDated {long}",
        line="line {n}",
        sku="stock code {sku}",
        description="the {desc}",
        templates={
            "qty": "The quantity for {t} now reads {q}.",
            "delete": "{t} has been withdrawn from the schedule.",
            "substitute": "{t} is to be supplied as {new} ({newdesc}).",
            "discount": "A further {pct}% reduction applies to {t}.",
            "discount_superseding": "A {pct}% reduction applies to {t} instead of the earlier "
            "reduction.",
            "extended": "The line total for {t} is agreed at {amount}.",
        },
    ),
    "F": AddendumStyle(
        doc_ids=("supplement-1.md", "supplement-2.md"),
        bullets=True,
        revisions=True,
        header="## Supplement {rev}\n\nIssued on {iso}",
        line="Position {n}",
        sku="Material {sku}",
        description="The {desc}",
        templates={
            "qty": "{t}: order quantity amended to {q}",
            "delete": "{t}: position dropped",
            "substitute": "{t}: deliver {new} ({newdesc}) as the alternative material",
            "discount": "{t}: extra rebate of {pct}%",
            "discount_superseding": "{t}: rebate of {pct}% replaces the earlier rebate",
            "extended": "{t}: net value agreed at {amount}",
        },
    ),
    "G": AddendumStyle(
        doc_ids=("addendum-1.txt", "addendum-2.txt"),
        bullets=False,
        revisions=True,
        header="Addendum {rev}, effective {iso}",
        line="Line {n}",
        sku="SKU {sku}",
        description="The {desc}",
        templates={
            "qty": "{t}: unit quantity revised to {q}.",
            "delete": "{t} is withdrawn.",
            "substitute": "{t}: ship {new} ({newdesc}) as the replacement.",
            "discount": "{t}: a further net discount of {pct}% applies.",
            "discount_superseding": "{t}: a net discount of {pct}% supersedes the earlier one.",
            "extended": "{t}: net line total fixed at {amount}.",
        },
    ),
    "H": AddendumStyle(
        doc_ids=("notes-1.txt", "notes-2.md"),
        bullets=False,
        revisions=True,
        header="Supply notes, revision {rev}, dated {iso}",
        line="the {desc}",
        sku="the {desc}",
        description="the {desc}",
        templates={
            "qty": "The quantity of {t} changes to {q} units.",
            "delete": "We no longer require {t}.",
            "substitute": "Please supply {new} ({newdesc}) in place of {t}.",
            "discount": "A discount of {pct}% has been agreed for {t}.",
            "discount_superseding": "A discount of {pct}% now applies to {t} and replaces the "
            "earlier discount.",
            "extended": "The agreed line total for {t} is {amount}.",
        },
    ),
    # --- Fresh unseen v2 confirmatory dialects I-L (ADR-005) ---
    "I": AddendumStyle(
        doc_ids=("bid-clarification-1.txt", "bid-clarification-2.md"),
        bullets=False,
        revisions=True,
        header="Bid clarification {rev}\nIssued {long}",
        line="Sequence {n}",
        sku="Catalog ref {sku}",
        description="the {desc}",
        templates={
            "qty": "Update {t} order volume to {q}.",
            "delete": "Remove {t} from this bid.",
            "substitute": "For {t}, substitute {new} ({newdesc}).",
            "discount": "Apply an additional {pct}% commercial discount to {t}.",
            "discount_superseding": "Apply a {pct}% commercial discount to {t}, replacing prior "
            "discounts.",
            "extended": "Fix the extended net amount for {t} at {amount}.",
        },
    ),
    "J": AddendumStyle(
        doc_ids=("bom-delta-1.md", "bom-delta-2.md"),
        bullets=True,
        revisions=True,
        header="## BOM revision {rev}\n\nEffective {iso}",
        line="Index {n}",
        sku="Item code {sku}",
        description="The {desc}",
        templates={
            "qty": "{t}: required quantity adjusted to {q}",
            "delete": "{t}: component removed from BOM",
            "substitute": "{t}: replace with {new} ({newdesc})",
            "discount": "{t}: apply {pct}% extra discount on net rate",
            "discount_superseding": "{t}: {pct}% discount supersedes earlier rate reduction",
            "extended": "{t}: line net amount fixed at {amount}",
        },
    ),
    "K": AddendumStyle(
        doc_ids=("nachtrag-1.txt", "nachtrag-2.txt"),
        bullets=False,
        revisions=True,
        header="Commercial Addendum {rev}\nDate: {dotted}",
        line="Pos {n}",
        sku="Artikel {sku}",
        description="The {desc}",
        templates={
            "qty": "{t}: quantity updated to {q}.",
            "delete": "{t}: item cancelled from offer.",
            "substitute": "{t}: supply {new} ({newdesc}) instead of {old}.",
            "discount": "{t}: grant additional {pct}% discount.",
            "discount_superseding": "{t}: {pct}% discount replaces the previous discount.",
            "extended": "{t}: agreed net sum {amount}.",
        },
        decimal_comma=True,
    ),
    "L": AddendumStyle(
        doc_ids=("rfq-amend-1.txt", "rfq-amend-2.md"),
        bullets=False,
        revisions=True,
        header="RFQ Amendment {rev}, effective {iso}",
        line="RFQ line {n}",
        sku="Drawing {sku}",
        description="The {desc}",
        templates={
            "qty": "{t}: revise total units to {q}.",
            "delete": "{t}: withdraw from RFQ.",
            "substitute": "{t}: replace drawing with {new} ({newdesc}).",
            "discount": "{t}: additional {pct}% net price reduction applies.",
            "discount_superseding": "{t}: {pct}% net price reduction supersedes earlier discount.",
            "extended": "{t}: net extended total agreed at {amount}.",
        },
    ),
}


@dataclass
class OpInstance:
    """One clause to render: a scenario op with drawn operands, bound to its target line."""

    slot: str
    scenario: Scenario
    op: AmendmentOp
    operand: Decimal | str | None
    mode: DiscountMode | None
    new_description: str | None
    doc_index: int  # 0: later-dated addendum, 1: earlier-dated addendum
    target_kind: TargetKind
    line_no: str
    sku: str
    description: str
    old_sku: str
    amount_text: str | None = None


@dataclass(frozen=True)
class RenderedClause:
    instance: OpInstance
    doc_id: str
    span: SpanRef
    clause: str
    target_text: str
    gold_op: GoldOp


def _number(value: Decimal, comma: bool) -> str:
    text = decimal_str(value)
    return text.replace(".", ",") if comma else text


def _template_key(instance: OpInstance) -> str:
    if instance.op is Op.SET_QUANTITY:
        return "qty"
    if instance.op is Op.DELETE_LINE:
        return "delete"
    if instance.op is Op.SUBSTITUTE_ITEM:
        return "substitute"
    if instance.op is Op.APPLY_DISCOUNT:
        return "discount_superseding" if instance.mode == "superseding" else "discount"
    if instance.op is Op.SET_EXTENDED_PRICE:
        return "extended"
    raise ValueError(f"no clause template for {instance.op}")


def target_phrase(style: AddendumStyle, instance: OpInstance) -> tuple[str, str]:
    """(phrase in the clause, the target text recorded in gold)."""
    if instance.target_kind == "description":
        return style.description.format(desc=instance.description), instance.description
    if instance.target_kind == "sku":
        return style.sku.format(sku=instance.sku, desc=instance.description), instance.sku
    phrase = style.line.format(n=instance.line_no, sku=instance.sku, desc=instance.description)
    return phrase, instance.line_no


def clause_text(style: AddendumStyle, instance: OpInstance) -> tuple[str, str]:
    phrase, target = target_phrase(style, instance)
    comma = style.decimal_comma
    operand = instance.operand
    values = {
        "t": phrase,
        "q": _number(operand, comma) if isinstance(operand, Decimal) else "",
        "pct": _number(operand, comma) if isinstance(operand, Decimal) else "",
        "amount": instance.amount_text or "",
        "old": instance.old_sku,
        "new": operand if isinstance(operand, str) else "",
        "newdesc": instance.new_description or "",
    }
    text = style.templates[_template_key(instance)].format(**values)
    return text[0].upper() + text[1:], target


@dataclass(frozen=True)
class AddendumDates:
    later: date
    earlier: date
    revision: int


def addendum_dates(d: Draws) -> AddendumDates:
    earlier = date(2026, 2, 2) + timedelta(days=d.integer("addenda/base_day", 0, 40))
    later = earlier + timedelta(days=d.integer("addenda/gap_days", 7, 45))
    return AddendumDates(later=later, earlier=earlier, revision=d.integer("addenda/rev", 1, 6))


def render_addenda(
    dialect: Dialect,
    d: Draws,
    instances: Sequence[OpInstance],
    extra_docs: int = 0,
) -> tuple[list[TextDocIR], list[RenderedClause]]:
    """Render one or two addenda. Doc 1 is later-dated but carries the lower revision number."""
    style = ADDENDA[dialect]
    dates = addendum_dates(d)
    used = {i.doc_index for i in instances} | set(range(1 + extra_docs)) | {0}
    texts: list[TextDocIR] = []
    clauses: list[RenderedClause] = []
    ordered_ids = sorted(style.doc_ids[i] for i in used)
    for index in sorted(used):
        doc_id = style.doc_ids[index]
        effective = dates.later if index == 0 else dates.earlier
        revision = dates.revision + index if style.revisions else None
        header = style.header.format(
            rev=revision if revision is not None else "",
            iso=effective.isoformat(),
            long=f"{effective.day} {MONTHS[effective.month - 1]} {effective.year}",
            dotted=f"{effective.day:02d}.{effective.month:02d}.{effective.year}",
        )
        own = [i for i in instances if i.doc_index == index]
        lines = [clause_text(style, i) for i in own]
        prefix = "- " if style.bullets else ""
        boilerplate = d.choice(f"addenda/{index}/boilerplate", BOILERPLATE)
        body = "\n".join(f"{prefix}{text}" for text, _ in lines)
        closing = f"{prefix}{boilerplate}" if style.bullets else boilerplate
        raw = f"{header}\n\n{body}\n{closing}\n" if body else f"{header}\n\n{closing}\n"
        text_ir = make_text(doc_id, raw)
        texts.append(text_ir)
        sentences = [text_ir.text[s.start : s.end] for s in text_ir.sentences]
        for instance, (clause, target) in zip(own, lines, strict=True):
            matches = [k for k, sentence in enumerate(sentences) if sentence == clause]
            if len(matches) != 1:
                raise AssertionError(f"clause is not exactly one sentence: {clause!r}")
            k = matches[0]
            gold_op = GoldOp(
                amendment_id=f"{doc_id}#{k}",
                effective_date=effective,
                revision_num=revision,
                doc_order=ordered_ids.index(doc_id),
                sentence_index=k,
                op=instance.op,
                operand=instance.operand,
                mode=instance.mode,
                new_description=instance.new_description,
            )
            clauses.append(
                RenderedClause(instance, doc_id, text_ir.sentences[k], clause, target, gold_op)
            )
    return texts, clauses
