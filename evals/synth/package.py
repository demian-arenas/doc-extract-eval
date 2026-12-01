"""Package assembly: recipe → items → workbook → addenda → gold and `DocumentIR` (SPEC §6.1)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from doc_extract_eval.domain.canonical import quantize_extended_price
from doc_extract_eval.domain.enums import AmendmentOp, CurrencyCode, DerivationKind
from doc_extract_eval.domain.models import CellRef, DocumentIR, LineField, item_id_for

from . import GENERATOR_VERSION
from .addenda import OpInstance, RenderedClause, render_addenda
from .amend import SCENARIOS, GoldOp, Scenario, apply_amendments, canonical
from .dialects import DIALECTS, DialectDef, Placement, Rendered, SheetBuilder, stated_sum
from .gold import (
    GOLD_FIELDS,
    SUB_STRATA,
    AmendmentStep,
    Dialect,
    GoldAmendment,
    GoldLineItem,
    GoldNegative,
    PackageGold,
    PackageTag,
    Provenance,
    Split,
)
from .items import STRATUM_BUILDERS, ItemContext, ItemSpec, jaccard
from .model import PackageModel, make_workbook
from .rng import Draws
from .vocab import BENIGN_COMMENTS
from .xlsx import write_xlsx

Op = AmendmentOp
DISCOUNTS = tuple(Decimal(p) for p in ("2", "2.5", "3", "4", "5", "7.5", "8", "10", "12", "15"))
OVERRIDE_FACTORS = tuple(Decimal(f) for f in ("0.80", "0.85", "0.90", "0.95"))
DEV_LONG_INDICES = frozenset({4, 10})
LONG_TABLE_ROWS = 60
CONTINUATION_EVERY = 30


@dataclass(frozen=True)
class Slot:
    key: str
    stratum: str
    sub: str | None
    scenario: Scenario | None = None


@dataclass(frozen=True)
class PackageSpec:
    """Everything a package's content depends on: seed, id, dialect, rotation index, recipe."""

    package_id: str
    dialect: Dialect
    seed: str
    split: Split
    index: int
    extra_slots: tuple[Slot, ...] = ()


@dataclass(frozen=True)
class GeneratedPackage:
    spec: PackageSpec
    model: PackageModel
    xlsx: bytes
    ir: DocumentIR
    gold: PackageGold
    hidden_slots: tuple[str, ...] = ()


# Generator 1.1.0 stratum block: every package draws these slots, in every dialect. Hard strata
# (conversions, ambiguous measures, amendments, implicit unanswerables) outnumber clean rows;
# three clean rows remain so dialect A's three formula forms (absent, empty, cached) all occur.
BLOCK: tuple[tuple[str, int], ...] = (
    ("clean", 3),
    ("dialect_headers", 2),
    ("uom_pack_price_basis", 3),
    ("ambiguous_measure", 6),
    ("cross_doc_amendment", 6),
    ("unanswerable_explicit", 1),
    ("unanswerable_implicit", 3),
)
# A long table fills its main sheet with row-local strata in these shares. Amendments stay in
# the block, so addenda stay bounded; dialect headers and a missing lead-time column live on
# their own sheets.
FILLER_CYCLE = (
    "clean",
    "uom_pack_price_basis",
    "ambiguous_measure",
    "ambiguous_measure",
    "unanswerable_implicit",
)
FILLER_SUBS: dict[str, tuple[str, ...]] = {
    "uom_pack_price_basis": SUB_STRATA["uom_pack_price_basis"],
    "ambiguous_measure": SUB_STRATA["ambiguous_measure"],
    "unanswerable_implicit": tuple(
        sub for sub in SUB_STRATA["unanswerable_implicit"] if sub != "missing_lead_time_column"
    ),
}
_KEYS = {
    "uom_pack_price_basis": "uom",
    "ambiguous_measure": "ambiguous",
    "cross_doc_amendment": "amendment",
    "unanswerable_explicit": "explicit",
    "unanswerable_implicit": "implicit",
}


def recipe(spec: PackageSpec, d: Draws) -> list[Slot]:
    """The package's slots; sub-strata rotate with the index so each dialect covers them all."""
    i = spec.index
    slots: list[Slot] = []
    for stratum, count in BLOCK:
        key = _KEYS.get(stratum, stratum)
        subs = SUB_STRATA[stratum]  # type: ignore[index]
        for k in range(count):
            if stratum == "cross_doc_amendment":
                scenario = SCENARIOS[(count * i + k) % len(SCENARIOS)]
                slots.append(Slot(f"{key}/{k}", stratum, scenario.sub, scenario))
            else:
                sub = subs[(count * i + k) % len(subs)] if subs else None
                slots.append(Slot(f"{key}/{k}", stratum, sub))
        if stratum == "uom_pack_price_basis" and spec.dialect == "F":
            # packs sized only in descriptions; a "per N" price-unit column
            slots.append(Slot("uom/pack", stratum, "pack_in_description"))
            slots.append(Slot("uom/per", stratum, "price_unit_column"))
    rows = long_rows(spec, d)
    if rows:
        main = [s for s in slots if s.stratum != "dialect_headers"]
        count = sum(1 for s in main if s.sub != "missing_lead_time_column")
        seen: dict[str, int] = {}
        for k in range(max(0, rows - count)):
            stratum = FILLER_CYCLE[k % len(FILLER_CYCLE)]
            n = seen[stratum] = seen.get(stratum, -1) + 1
            subs = FILLER_SUBS.get(stratum, ())
            sub = subs[(i + n) % len(subs)] if subs else None
            slots.append(Slot(f"filler/{k}", stratum, sub))
    return [*slots, *spec.extra_slots]


def long_rows(spec: PackageSpec, d: Draws) -> int:
    if spec.dialect == "E":
        return d.integer("long/rows", LONG_TABLE_ROWS, 200)
    if spec.dialect in {"A", "B", "C", "D"} and spec.index in DEV_LONG_INDICES:
        return d.integer("long/rows", LONG_TABLE_ROWS, 72)
    if spec.dialect == "L" and spec.index % 2 == 0:
        return d.integer("long/rows", 50, 80)
    return 0


@dataclass
class Flags:
    formula: bool
    hidden_row: bool
    hidden_sheet: str | None  # sheet state
    comment: bool
    second_addendum: bool


def flags(spec: PackageSpec) -> Flags:
    i = spec.index
    return Flags(
        formula=spec.dialect in {"A", "I"} and i % 2 == 1,
        hidden_row=i % 3 == 1,
        hidden_sheet=("veryHidden" if i % 12 == 7 else "hidden") if i % 6 == 1 else None,
        comment=i % 4 == 2,
        second_addendum=i % 2 == 0,
    )


@dataclass
class Layout:
    rendered: Rendered
    hidden_specs: list[ItemSpec] = field(default_factory=list)


def _builder(
    dialect: DialectDef,
    out: Rendered,
    name: str,
    extra: str | None = None,
    state: str = "visible",
    sheet_style_index: int = 0,
) -> SheetBuilder:
    style = dialect.main_sheets[min(sheet_style_index, len(dialect.main_sheets) - 1)][1]
    return SheetBuilder(dialect, out, dialect.workbook, name, style, state, extra)


def _main_items(
    b: SheetBuilder,
    specs: Sequence[ItemSpec],
    d: Draws,
    formulas: dict[str, str],
    hidden: ItemSpec | None,
    dialect: DialectDef,
    footer_specs: Sequence[ItemSpec] | None,
) -> list[ItemSpec]:
    """Write one sheet's table body with grouping and labels; ``footer_specs`` sum the footer."""
    regular = [s for s in specs if s.section_note is None]
    noted = [s for s in specs if s.section_note is not None]
    g_draws = d if dialect.code in {"G", "L"} else None
    written: list[ItemSpec] = []

    def put(spec: ItemSpec) -> None:
        b.item(spec, formula=formulas.get(spec.slot), g_draws=g_draws)
        written.append(spec)
        if hidden is not None and len(written) == 2:
            placement = b.item(hidden, hidden=True, numbered=False, g_draws=g_draws)
            b.out.negatives.append(_row_negative("hidden_row", hidden, placement, b))

    if dialect.grouping == "groups":
        groups: list[list[ItemSpec]] = []
        rest = list(regular)
        while rest:
            size = d.integer(f"groups/{len(groups)}/size", 3, 5)
            groups.append(rest[:size])
            rest = rest[size:]
        for g, group in enumerate(groups, start=1):
            b.label("section_header", f"Group {g}")
            for spec in group:
                put(spec)
            b.label("subtotal", "Group total", stated_sum(group))
    elif dialect.grouping == "sections":
        half = (len(regular) + 1) // 2
        names = ("fittings and fixings", "electrical parts and tools")
        for n, section in enumerate((regular[:half], regular[half:]), start=1):
            b.label("section_header", f"Section {n} – {names[n - 1]}")
            for k, spec in enumerate(section):
                put(spec)
                if n == 1 and len(section) > 2 and k == len(section) // 2 - 1:
                    running = stated_sum(section[: k + 1])
                    b.label("carried_forward", "Carried forward", running)
                    b.label("carried_forward", "Brought forward", running)
            b.label("subtotal", "Section sum", stated_sum(section))
    elif dialect.grouping == "pages":
        for k, spec in enumerate(regular):
            if k and k % CONTINUATION_EVERY == 0:
                running = stated_sum(regular[:k])
                b.label("carried_forward", "Carried forward", running)
                b.row += 1
                b.header(dialect.main)
                b.label("carried_forward", "Brought forward", running)
            put(spec)
    else:
        for spec in regular:
            put(spec)
    for spec in noted:
        assert spec.section_note is not None
        b.label("section_header", spec.section_note)
        put(spec)
    if dialect.grouping == "pages":
        b.label("subtotal", "Sheet total", stated_sum(written))
    if footer_specs is not None:
        running = stated_sum(footer_specs or written)
        for kind, label in dialect.footer:
            if label == "Freight":
                freight = d.money("footer/freight", "25.00", "95.00")
                b.label(kind, label, freight)
                running += freight
            else:
                b.label(kind, label, running)
    return written


def render_workbook(
    spec: PackageSpec, d: Draws, specs: Sequence[ItemSpec], ctx: ItemContext, f: Flags
) -> Layout:
    dialect = DIALECTS[spec.dialect]
    out = Rendered()
    layout = Layout(out)
    main = [s for s in specs if s.table == "main"]
    order = d.ordering("main/order", [s.slot for s in main])
    by_slot = {s.slot: s for s in main}
    ordered = [by_slot[k] for k in order]
    ordered = [s for s in ordered if s.section_note is None] + [
        s for s in ordered if s.section_note is not None
    ]
    formulas: dict[str, str] = {}
    if f.formula:
        clean = [s for s in ordered if s.stratum == "clean"]
        for spec_, form in zip(clean, ("absent", "empty", "cached"), strict=False):
            formulas[spec_.slot] = form
            spec_.formula = form  # type: ignore[assignment]
            if form != "cached":
                spec_.gold.derivations["extended_price"] = DerivationKind.EXTENDED_FROM_QTY_UNIT
    hidden = STRATUM_BUILDERS["clean"](ctx, "hidden/row", None) if f.hidden_row else None
    if hidden is not None:
        layout.hidden_specs.append(hidden)

    if spec.dialect == "E":
        count = d.integer("e/sheets", 3, 5)
        size = -(-len(ordered) // count)
        chunks = [ordered[k : k + size] for k in range(0, len(ordered), size)]
        for n, chunk in enumerate(chunks, start=1):
            b = _builder(dialect, out, f"Schedule {n}", extra=f"part {n}")
            b.header(dialect.main)
            last = n == len(chunks)
            _main_items(b, chunk, d, formulas, hidden if n == 1 else None, dialect,
                        ordered if last else None)  # fmt: skip
    elif spec.dialect in {"H", "I"}:
        regular = [s for s in ordered if s.section_note is None]
        noted = [s for s in ordered if s.section_note is not None]
        halves = [regular[0::2], regular[1::2] + noted]
        for n, (name, _) in enumerate(dialect.main_sheets):
            b = _builder(dialect, out, name, sheet_style_index=n)
            b.header(dialect.main)
            _main_items(b, halves[n], d, formulas, hidden if n == 0 else None, dialect, [])
    elif spec.dialect == "L" and len(ordered) > 35:
        count = 2 if len(ordered) <= 60 else 3
        size = -(-len(ordered) // count)
        chunks = [ordered[k : k + size] for k in range(0, len(ordered), size)]
        for n, chunk in enumerate(chunks, start=1):
            b = _builder(dialect, out, f"RFQ Part {n}", extra=f"part {n}")
            b.header(dialect.main)
            last = n == len(chunks)
            _main_items(b, chunk, d, formulas, hidden if n == 1 else None, dialect,
                        ordered if last else None)  # fmt: skip
            out.header_maps.extend(b.g_header_maps())
    else:
        b = _builder(dialect, out, dialect.main_sheets[0][0])
        b.header(dialect.main)
        _main_items(b, ordered, d, formulas, hidden, dialect, [])
        if dialect.code in {"G", "L"}:
            out.header_maps.extend(b.g_header_maps())

    for table_kind, sheet_name, table in (
        ("secondary", dialect.secondary_sheet, dialect.secondary),
        ("no_lead", dialect.no_lead_sheet, dialect.no_lead),
    ):
        own = [s for s in specs if s.table == table_kind]
        if not own:
            continue
        b = _builder(dialect, out, sheet_name)
        b.header(table)
        for item in own:
            b.item(item)
        b.label("footer_total", "Total", stated_sum(own))

    if f.hidden_sheet is not None:
        archive = [STRATUM_BUILDERS["clean"](ctx, f"archive/{k}", None) for k in range(3)]
        layout.hidden_specs.extend(archive)
        b = _builder(dialect, out, dialect.archive_sheet, state=f.hidden_sheet)
        b.header(dialect.secondary)
        for item in archive:
            placement = b.item(item, numbered=False)
            out.negatives.append(_row_negative("hidden_sheet_row", item, placement, b))
    if f.comment:
        first = next(s for s in ordered if s.stratum == "clean")
        placement = out.placements[first.slot]
        sheet = next(sh for sh in out.sheets if sh.name == placement.sheet)
        cell = placement.cells["desc"]
        sheet.comment(cell.row, cell.col, d.choice("comment/text", BENIGN_COMMENTS))
    return layout


def _row_negative(kind: str, item: ItemSpec, placement: Placement, b: SheetBuilder) -> GoldNegative:
    return GoldNegative(
        kind=kind,  # type: ignore[arg-type]
        anchor=b.ref(placement.cells["desc"]),
        line_no=placement.line_no,
        sku=item.sku,
        description=item.description,
        quantity=item.qty,
        unit_price=item.price,
    )


def op_instances(
    spec: PackageSpec,
    d: Draws,
    specs: Sequence[ItemSpec],
    slots: Sequence[Slot],
    layout: Layout,
    ctx: ItemContext,
    f: Flags,
) -> list[OpInstance]:
    dialect = DIALECTS[spec.dialect]
    instances: list[OpInstance] = []
    by_slot = {s.slot: s for s in specs}
    for k, slot in enumerate(s for s in slots if s.scenario is not None):
        scenario = slot.scenario
        assert scenario is not None
        item = by_slot[slot.key]
        placement = layout.rendered.placements[slot.key]
        style = dict(dialect.main_sheets).get(placement.sheet, dialect.main_sheets[0][1])
        target = scenario.target
        if spec.dialect == "H" or (spec.dialect == "I" and spec.index % 2 == 0):
            target = "description"
        elif spec.dialect in {"E", "K"} and target == "line_no":
            target = "sku"
        has_early = any(o.when == "early" for o in scenario.ops)
        moved = f.second_addendum and k == 2 and not has_early
        qty_base = item.gold.values["quantity"]
        assert isinstance(qty_base, Decimal)
        quantity_values = [qty_base]
        discounts: list[Decimal] = []
        for n, op_spec in enumerate(scenario.ops):
            path = f"{slot.key}/op{n}"
            operand: Decimal | str | None = None
            new_description: str | None = None
            amount_text: str | None = None
            if op_spec.op is Op.SET_QUANTITY:
                operand = quantity_values[-1] + d.integer(f"{path}/qty_delta", 1, 60)
                quantity_values.append(operand)
            elif op_spec.op is Op.APPLY_DISCOUNT:
                options = [p for p in DISCOUNTS if p not in discounts]
                operand = d.choice(f"{path}/percent", options)
                discounts.append(operand)
            elif op_spec.op is Op.SET_EXTENDED_PRICE:
                base_extended = item.gold.values["extended_price"]
                assert isinstance(base_extended, Decimal)
                factor = d.choice(f"{path}/factor", OVERRIDE_FACTORS)
                operand = quantize_extended_price(base_extended * factor)
                amount_text = style.money.digits(operand)
            elif op_spec.op is Op.SUBSTITUTE_ITEM:
                operand = ctx.sku(f"{slot.key}/substitute")
                new_description = ctx.description(f"{slot.key}/substitute", item.product)
            instances.append(
                OpInstance(
                    slot=slot.key,
                    scenario=scenario,
                    op=op_spec.op,
                    operand=operand,
                    mode=op_spec.mode,
                    new_description=new_description,
                    doc_index=1 if (op_spec.when == "early" or moved) else 0,
                    target_kind=target,
                    line_no=placement.line_no or "",
                    sku=item.sku,
                    description=item.description,
                    old_sku=item.sku,
                    amount_text=amount_text,
                )
            )
    return instances


def _base_strings(values: dict[LineField, object]) -> dict[LineField, str | None]:
    return {name: canonical(values.get(name)) for name in GOLD_FIELDS}


def build_package(spec: PackageSpec) -> GeneratedPackage:
    d = Draws(spec.seed, spec.package_id)
    dialect = DIALECTS[spec.dialect]
    ctx = ItemContext(d, dialect.sku_format)
    slots = recipe(spec, d)
    specs = [STRATUM_BUILDERS[s.stratum](ctx, s.key, s.sub) for s in slots]
    for slot, item in zip(slots, specs, strict=True):
        if slot.scenario is not None:
            item.modifiers = slot.scenario.modifiers
    f = flags(spec)
    layout = render_workbook(spec, d, specs, ctx, f)
    rendered = layout.rendered
    instances = op_instances(spec, d, specs, slots, layout, ctx, f)
    texts, clauses = render_addenda(spec.dialect, d, instances)
    workbook = make_workbook(dialect.workbook, rendered.sheets)
    model = PackageModel(spec.package_id, workbook, tuple(texts), frozenset(rendered.empty_v))
    xlsx = write_xlsx(model)
    ir = model.document_ir(xlsx)

    items: list[GoldLineItem] = []
    negatives = list(rendered.negatives)
    amendments: list[GoldAmendment] = []
    clauses_by_slot: dict[str, list[RenderedClause]] = {}
    for clause in clauses:
        clauses_by_slot.setdefault(clause.instance.slot, []).append(clause)
    outcomes: dict[str, str] = {}
    for item in specs:
        placement = rendered.placements.get(item.slot)
        if placement is None:
            continue
        g = item.gold
        values: dict[LineField, object] = dict(g.values)
        values["currency"] = placement.currency
        base = _base_strings(values)
        reasons = dict(g.null_reasons)
        derivations = dict(g.derivations)
        steps: tuple[AmendmentStep, ...] = ()
        pre_substitution = None
        anchor = CellRef(doc_id=dialect.workbook, sheet=placement.sheet,
                         cell=placement.cells["desc"].ref)  # fmt: skip
        own = clauses_by_slot.get(item.slot, [])
        if own:
            ops: list[GoldOp] = [c.gold_op for c in own]
            result = apply_amendments(values, reasons, derivations, ops)
            outcomes.update(result.outcomes)
            if result.deleted_by is not None:
                negatives.append(
                    GoldNegative(
                        kind="deleted_by_addendum",
                        anchor=anchor,
                        line_no=placement.line_no,
                        sku=item.sku,
                        description=item.description,
                        quantity=item.qty,
                        unit_price=item.price,
                        source_stratum="cross_doc_amendment",
                        amendment_id=result.deleted_by,
                    )
                )
                continue
            values, reasons, derivations = result.values, result.null_reasons, result.derivations
            steps = tuple(result.steps)
            pre_substitution = result.pre_substitution_sku
        modifiers = item.modifiers
        if own and spec.dialect == "H" and "target_by_description" not in modifiers:
            modifiers = (*modifiers, "target_by_description")
        items.append(
            GoldLineItem(
                item_id=item_id_for(anchor),
                anchor=anchor,
                line_no=placement.line_no,
                stratum=item.stratum,
                sub_stratum=item.sub,
                modifiers=modifiers,
                source_sku=item.sku,
                source_description=item.description,
                sku=values["sku"],  # type: ignore[arg-type]
                description=values["description"],  # type: ignore[arg-type]
                quantity=values["quantity"],  # type: ignore[arg-type]
                uom=values["uom"],  # type: ignore[arg-type]
                unit_price=values["unit_price"],  # type: ignore[arg-type]
                extended_price=values["extended_price"],  # type: ignore[arg-type]
                currency=CurrencyCode(str(values["currency"])),
                lead_time_days=values["lead_time_days"],  # type: ignore[arg-type]
                null_reasons=reasons,
                derivations=derivations,
                currency_cue=placement.currency_cue,
                context_cue=g.context_cue,
                pack_size=g.pack_size,
                price_basis=g.price_basis,
                provenance=Provenance(
                    base=base, steps=steps, pre_substitution_sku=pre_substitution
                ),
            )
        )
    for clause in clauses:
        instance = clause.instance
        target_anchor = rendered.placements[instance.slot].cells["desc"]
        target_ref = CellRef(
            doc_id=dialect.workbook,
            sheet=rendered.placements[instance.slot].sheet,
            cell=target_anchor.ref,
        )
        amendments.append(
            GoldAmendment(
                amendment_id=clause.gold_op.amendment_id,
                doc_id=clause.doc_id,
                span=clause.span,
                clause=clause.clause,
                scenario=instance.scenario.sub,
                modifiers=instance.scenario.modifiers,
                op=instance.op,
                target_item_id=item_id_for(target_ref),
                target_kind=instance.target_kind,
                target_text=clause.target_text,
                operand=canonical(instance.operand),
                new_description=instance.new_description,
                discount_mode=instance.mode,
                effective_date=clause.gold_op.effective_date,
                revision_num=clause.gold_op.revision_num,
                outcome=outcomes[clause.gold_op.amendment_id],  # type: ignore[arg-type]
            )
        )
    tags: list[PackageTag] = []
    if long_rows(spec, d):
        tags.append("long_table")
    if f.formula:
        tags.append("formula_uncached")
    if len(texts) > 1:
        tags.append("multi_addendum")
    if f.hidden_row or f.hidden_sheet:
        tags.append("hidden_content")
    gold = PackageGold(
        package_id=spec.package_id,
        split=spec.split,
        dialect=spec.dialect,
        seed=spec.seed,
        generator_version=GENERATOR_VERSION,
        tags=tuple(tags),
        semantic_sha256=ir.semantic_sha256,
        documents=(dialect.workbook, *sorted(t.doc_id for t in texts)),
        items=tuple(sorted(items, key=_anchor_key(rendered))),
        negatives=tuple(negatives),
        amendments=tuple(sorted(amendments, key=lambda a: (a.doc_id, a.span.start))),
        header_maps=tuple(rendered.header_maps),
    )
    _check_description_targets(gold)
    return GeneratedPackage(spec, model, xlsx, ir, gold, tuple(s.slot for s in layout.hidden_specs))


def _anchor_key(rendered: Rendered) -> Callable[[GoldLineItem], tuple[int, int]]:
    positions = {sheet.name: n for n, sheet in enumerate(rendered.sheets)}

    def key(item: GoldLineItem) -> tuple[int, int]:
        return (positions[item.anchor.sheet], item.anchor.row)

    return key


def _check_description_targets(gold: PackageGold) -> None:
    """A description target must resolve uniquely at Jaccard ≥ 0.8 among visible lines (§5.6)."""
    lines = {i.item_id: i.source_description for i in gold.items}
    lines.update(
        {
            f"deleted:{n.amendment_id}": n.description or ""
            for n in gold.negatives
            if n.kind == "deleted_by_addendum"
        }
    )
    for amendment in gold.amendments:
        if amendment.target_kind != "description":
            continue
        scores = sorted(
            ((jaccard(amendment.target_text, text), key) for key, text in lines.items()),
            reverse=True,
        )
        best, runner_up = scores[0][0], scores[1][0] if len(scores) > 1 else Decimal(0)
        if best < Decimal("0.8") or runner_up >= Decimal("0.8"):
            raise AssertionError(f"description target is not unique: {amendment.clause!r}")
