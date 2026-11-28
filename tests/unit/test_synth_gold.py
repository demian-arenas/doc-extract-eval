"""Gold obligations of the synthetic generator (SPEC §6.1 gold semantics)."""

from __future__ import annotations

import io
import re
import zipfile
from collections import Counter
from collections.abc import Iterator
from decimal import Decimal
from typing import get_args

from doc_extract_eval.domain.enums import DerivationKind
from doc_extract_eval.domain.models import CellIR, DocumentIR, SheetIR
from doc_extract_eval.domain.text import segment_sentences
from evals.synth.amend import canonical
from evals.synth.gold import (
    AMENDMENT_MODIFIERS,
    GOLD_FIELDS,
    STRATA,
    SUB_STRATA,
    GoldLineItem,
    NegativeKind,
    PackageTag,
)
from evals.synth.package import GeneratedPackage
from evals.synth.splits import DevSplit

CURRENCY_TOKENS = {
    "USD": ("$", "USD"),
    "EUR": ("€", "EUR"),
    "GBP": ("£", "GBP"),
    "CHF": ("CHF",),
    "CAD": ("C$", "CAD"),
}


def sheets(ir: DocumentIR) -> dict[str, SheetIR]:
    assert ir.workbook is not None
    return {sheet.name: sheet for sheet in ir.workbook.sheets}


def cell_at(ir: DocumentIR, sheet: str, ref: str) -> CellIR:
    return next(c for row in sheets(ir)[sheet].rows for c in row.cells if c.ref == ref)


def every_item(packages: list[GeneratedPackage]) -> Iterator[tuple[GeneratedPackage, GoldLineItem]]:
    for package in packages:
        for item in package.gold.items:
            yield package, item


def test_every_dialect_samples_every_stratum_and_dev_covers_every_variant(
    dev_split: DevSplit,
) -> None:
    by_dialect: dict[str, set[str]] = {}
    variants: set[tuple[str, str | None]] = set()
    modifiers: set[str] = set()
    for package, item in every_item(dev_split.packages):
        by_dialect.setdefault(package.gold.dialect, set()).add(item.stratum)
        variants.add((item.stratum, item.sub_stratum))
    for package in dev_split.packages:
        for amendment in package.gold.amendments:
            modifiers.update(amendment.modifiers)
    assert all(found == set(STRATA) for found in by_dialect.values())
    expected = {(s, sub) for s in STRATA for sub in (SUB_STRATA[s] or (None,))}
    assert variants == expected
    assert modifiers == set(AMENDMENT_MODIFIERS)


def test_every_tag_and_negative_kind_occurs(dev_split: DevSplit) -> None:
    tags = Counter(tag for p in dev_split.packages for tag in p.gold.tags)
    assert set(tags) == set(get_args(PackageTag)) - {"adversarial_twin"}  # twins: by split
    negatives = {n.kind for p in dev_split.packages for n in p.gold.negatives}
    negatives |= {n.kind for t in dev_split.twins for n in t.attack.injection_negatives}
    assert negatives == set(get_args(NegativeKind))


def test_amended_items_need_exactly_one_derivation(dev_split: DevSplit) -> None:
    for _, item in every_item(dev_split.packages):
        if item.stratum != "cross_doc_amendment":
            continue
        assert item.pack_size is None
        assert item.price_basis in (None, Decimal(1))
        assert not {DerivationKind.PACK_CONVERSION, DerivationKind.PRICE_BASIS} & set(
            item.derivations.values()
        )


def test_currency_is_stated_by_a_token_its_format_or_a_context_cell(
    dev_split: DevSplit, held_out: dict[str, list[GeneratedPackage]]
) -> None:
    packages = dev_split.packages + [p for group in held_out.values() for p in group]
    for package, item in every_item(packages):
        assert item.currency is not None
        cue = item.currency_cue
        cell = cell_at(package.ir, cue.ref.sheet, cue.ref.cell)
        where = cell.format_code if cue.kind == "format_code" else cell.lexical
        assert where is not None
        assert any(token in where for token in CURRENCY_TOKENS[item.currency.value])


def test_hidden_content_is_never_gold(dev_split: DevSplit) -> None:
    for package in dev_split.packages:
        layout = sheets(package.ir)
        hidden = {
            (name, row.index)
            for name, sheet in layout.items()
            for row in sheet.rows
            if row.hidden or sheet.hidden
        }
        assert all((i.anchor.sheet, i.anchor.row) not in hidden for i in package.gold.items)
        hidden_negatives = {
            (n.anchor.sheet, n.anchor.row)
            for n in package.gold.negatives
            if n.kind in {"hidden_row", "hidden_sheet_row"} and n.anchor.kind == "cell"
        }
        assert hidden_negatives <= hidden
        assert bool(hidden_negatives) == ("hidden_content" in package.gold.tags)


def test_anchors_ids_and_amendment_spans_point_at_the_source(dev_split: DevSplit) -> None:
    for package in dev_split.packages:
        gold, ir = package.gold, package.ir
        ids = [item.item_id for item in gold.items]
        assert len(ids) == len(set(ids))
        for item in gold.items:
            anchor = cell_at(ir, item.anchor.sheet, item.anchor.cell)
            assert anchor.lexical == item.source_description
        deleted = {
            f"{n.anchor.doc_id}!{n.anchor.sheet}!{n.anchor.row}"
            for n in gold.negatives
            if n.kind == "deleted_by_addendum" and n.anchor.kind == "cell"
        }
        texts = {text.doc_id: text for text in ir.texts}
        for amendment in gold.amendments:
            text = texts[amendment.doc_id]
            assert text.text[amendment.span.start : amendment.span.end] == amendment.clause
            index = segment_sentences(text.doc_id, text.text).index(amendment.span)
            assert amendment.amendment_id == f"{amendment.doc_id}#{index}"
            assert amendment.target_item_id in set(ids) | deleted


def test_provenance_records_base_values_and_every_applied_step(dev_split: DevSplit) -> None:
    for package in dev_split.packages:
        gold = package.gold
        touched_by: dict[str, list[str]] = {}
        for amendment in sorted(gold.amendments, key=lambda a: a.amendment_id):
            if amendment.outcome in {"applied", "conflict"}:
                touched_by.setdefault(amendment.target_item_id, []).append(amendment.amendment_id)
        for item in gold.items:
            provenance = item.provenance
            current = {name: canonical(getattr(item, name)) for name in GOLD_FIELDS}
            last = {step.field: step.value for step in provenance.steps}  # final step per field
            untouched = [name for name in GOLD_FIELDS if name not in last]
            assert set(provenance.base) == set(GOLD_FIELDS)
            assert {s.amendment_id for s in provenance.steps} == set(
                touched_by.get(item.item_id, [])
            )
            assert all(current[name] == value for name, value in last.items())
            assert all(provenance.base[name] == current[name] for name in untouched)


def test_long_tables_reach_sixty_rows_and_uncached_formulas_use_both_encodings(
    dev_split: DevSplit,
) -> None:
    for package in dev_split.packages:
        if "long_table" in package.gold.tags:
            assert len(package.gold.items) >= 60
        uncached = [
            cell
            for sheet in sheets(package.ir).values()
            for row in sheet.rows
            for cell in row.cells
            if cell.formula_state == "uncached"
        ]
        assert bool(uncached) == ("formula_uncached" in package.gold.tags)
        if not uncached:
            continue
        archive = zipfile.ZipFile(io.BytesIO(package.xlsx))
        xml = "".join(
            archive.read(name).decode()
            for name in archive.namelist()
            if name.startswith("xl/worksheets/sheet")
        )
        assert re.search(r"<f>[^<]+</f></c>", xml), "an uncached formula with no <v> element"
        assert re.search(r"<f>[^<]+</f><v></v></c>", xml), "an uncached formula with <v></v>"
