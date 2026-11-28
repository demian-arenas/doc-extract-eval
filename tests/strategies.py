"""Hypothesis strategies for the product models."""

from __future__ import annotations

from decimal import Decimal

from hypothesis import strategies as st

from doc_extract_eval.domain.a1 import cell_ref
from doc_extract_eval.domain.canonical import decimal_str, sha256_hex
from doc_extract_eval.domain.enums import AbstainReason, BaseUom, CurrencyCode, DerivationKind
from doc_extract_eval.domain.models import (
    CellIR,
    CellRef,
    Dec,
    Derivation,
    FieldValue,
    LineItem,
    RowIR,
    SheetIR,
    SpanRef,
    TextDocIR,
    WorkbookIR,
    item_id_for,
)
from doc_extract_eval.domain.semantic import BUILTIN_FORMAT_CODES
from doc_extract_eval.domain.text import normalize_text, segment_sentences

SHA = st.binary(min_size=1, max_size=8).map(sha256_hex)
decimals = st.decimals(
    min_value=Decimal("-1e9"), max_value=Decimal("1e9"), allow_nan=False, allow_infinity=False
)
safe_text = st.text(
    alphabet=st.characters(codec="utf-8", exclude_categories=("Cs", "Cc")), max_size=12
)
doc_ids = st.sampled_from(["quote.xlsx", "addendum-1.txt", "notes.md", "rev 2.md", "zz.txt"])


def lexical_forms(value: Decimal) -> st.SearchStrategy[str]:
    """Different source spellings of one number: canonical, trailing zeros, exponent."""
    canonical = decimal_str(value)
    padded = f"{canonical}{'' if '.' in canonical else '.'}000"
    return st.sampled_from([canonical, padded, f"{value:E}", str(value)])


@st.composite
def cells(draw: st.DrawFn, row: int, col: int) -> CellIR:
    kind = draw(st.sampled_from(["number", "text", "bool", "error"]))
    state = draw(st.sampled_from(["none", "none", "cached", "uncached"]))
    if kind == "number":
        lexical: str | None = draw(decimals.flatmap(lexical_forms))
    elif kind == "text":
        lexical = draw(safe_text)
    elif kind == "bool":
        lexical = draw(st.sampled_from(["TRUE", "FALSE", "1", "0"]))
    else:
        lexical = draw(st.sampled_from(["#DIV/0!", "#N/A", "#VALUE!"]))
    num_fmt_id = draw(st.sampled_from([0, 2, 4, 9, 49, 164, 165]))
    custom = draw(st.sampled_from(['"$"#,##0.00', "0.0000"]))
    return CellIR(
        ref=cell_ref(row, col),
        row=row,
        col=col,
        kind=kind,  # type: ignore[arg-type]
        lexical=None if state == "uncached" else lexical,
        formula=None if state == "none" else f"{cell_ref(row, 1)}*2",
        formula_state=state,  # type: ignore[arg-type]
        num_fmt_id=num_fmt_id,
        format_code=custom if num_fmt_id >= 164 else BUILTIN_FORMAT_CODES.get(num_fmt_id),
        comment=draw(st.none() | safe_text.filter(bool)),
    )


@st.composite
def rows(draw: st.DrawFn, index: int) -> RowIR:
    cols = sorted(draw(st.sets(st.integers(1, 30), min_size=1, max_size=4)))
    return RowIR(
        index=index, hidden=draw(st.booleans()), cells=tuple(draw(cells(index, c)) for c in cols)
    )


@st.composite
def sheets(draw: st.DrawFn, position: int) -> SheetIR:
    indices = sorted(draw(st.sets(st.integers(1, 200), max_size=4)))
    merged = draw(st.lists(st.sampled_from(["A1:B1", "C3:C4", "B11:D12"]), max_size=2, unique=True))
    return SheetIR(
        name=f"Sheet {position}",
        position=position,
        state=draw(st.sampled_from(["visible", "visible", "hidden", "veryHidden"])),
        declared_dimension=draw(st.none() | st.just("A1:XFD1048576")),
        observed_extent=draw(st.none() | st.just("A1:D9")),
        merged_ranges=tuple(merged),
        rows=tuple(draw(rows(i)) for i in indices),
        styled_empty_cells=draw(st.integers(0, 5000)),
    )


@st.composite
def workbooks(draw: st.DrawFn) -> WorkbookIR:
    count = draw(st.integers(1, 3))
    return WorkbookIR(
        doc_id="quote.xlsx",
        date1904=draw(st.booleans()),
        sheets=tuple(draw(sheets(p)) for p in range(count)),
        byte_sha256=draw(SHA),
    )


@st.composite
def text_docs(draw: st.DrawFn, doc_id: str) -> TextDocIR:
    raw = draw(st.text(alphabet="ab .;\n-1", max_size=60))
    text = normalize_text(raw)
    return TextDocIR(
        doc_id=doc_id,
        media_type="text/markdown" if doc_id.endswith(".md") else "text/plain",
        text=text,
        sentences=segment_sentences(doc_id, text),
        page_offsets=None,
        byte_sha256=sha256_hex(text.encode("utf-8")),
    )


@st.composite
def text_sets(draw: st.DrawFn) -> tuple[TextDocIR, ...]:
    names = draw(st.lists(st.sampled_from(["addendum-1.txt", "notes.md", "rev 2.md"]), unique=True))
    return tuple(draw(text_docs(name)) for name in names)


ANCHOR = CellRef(doc_id="quote.xlsx", sheet="Quote", cell="B7")


@st.composite
def field_values[T](
    draw: st.DrawFn, model: type[FieldValue[T]], values: st.SearchStrategy[T]
) -> FieldValue[T]:
    """A valid field: a cited value, an abstention, or a CITATION_MISMATCH downgrade."""
    value = draw(st.none() | values)
    if value is None:
        reason = draw(st.sampled_from(list(AbstainReason)))
        proposed = draw(values) if reason is AbstainReason.CITATION_MISMATCH else None
        evidence: tuple[CellRef | SpanRef, ...] = (ANCHOR,) if proposed is not None else ()
        return model(
            value=None,
            status="abstained",
            source="llm" if proposed is not None else "deterministic",
            evidence=evidence,
            derivation=None,
            abstain_reason=reason,
            proposed_value=proposed,
        )
    evidence = draw(
        st.sampled_from(
            [(ANCHOR,), (SpanRef(doc_id="addendum-1.txt", start=3, end=9),)],
        )
    )
    return model(
        value=value,
        status=draw(st.sampled_from(["extracted", "derived", "amended"])),
        source=draw(st.sampled_from(["deterministic", "llm"])),
        evidence=evidence,
        derivation=draw(
            st.none() | st.just(Derivation(kind=DerivationKind.IDENTITY, roles=("source",)))
        ),
        abstain_reason=None,
        proposed_value=None,
    )


money = st.decimals(min_value=0, max_value=Decimal("99999"), places=4)


@st.composite
def line_items(draw: st.DrawFn) -> LineItem:
    return LineItem(
        item_id=item_id_for(ANCHOR),
        anchor=ANCHOR,
        line_no=draw(st.none() | st.sampled_from(["1", "10", "A-3"])),
        sku=draw(field_values(FieldValue[str], st.sampled_from(["FX-20417", "B-1182"]))),
        description=draw(field_values(FieldValue[str], safe_text.filter(bool))),
        quantity=draw(field_values(FieldValue[Dec], decimals)),
        uom=draw(field_values(FieldValue[BaseUom], st.sampled_from(list(BaseUom)))),
        unit_price=draw(field_values(FieldValue[Dec], money)),
        extended_price=draw(field_values(FieldValue[Dec], money)),
        currency=draw(field_values(FieldValue[CurrencyCode], st.sampled_from(list(CurrencyCode)))),
        lead_time_days=draw(field_values(FieldValue[int], st.integers(0, 400))),
        amendments_applied=tuple(draw(st.lists(st.sampled_from(["a1", "a2"]), max_size=2))),
    )
