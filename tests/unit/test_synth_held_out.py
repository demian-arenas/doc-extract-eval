"""Held-out dialects E-H, checked structurally on a throwaway seed (SPEC §6.1).

Sealed splits are generated only at sealing time, so no test or generator code
may produce them; these tests draw scratch packages from ``structure-v1``.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest

from doc_extract_eval.domain.a1 import parse_range
from evals.synth.cli import main
from evals.synth.dialects import dev_header_vocabulary
from evals.synth.gold import STRATA
from evals.synth.package import GeneratedPackage
from evals.synth.splits import check_seed

REPO = Path(__file__).resolve().parents[2]
Packages = dict[str, list[GeneratedPackage]]


def visible_texts(package: GeneratedPackage) -> list[str]:
    assert package.ir.workbook is not None
    return [
        cell.lexical
        for sheet in package.ir.workbook.sheets
        if not sheet.hidden
        for row in sheet.rows
        for cell in row.cells
        if cell.kind == "text" and cell.lexical is not None
    ]


def test_every_held_out_package_samples_every_stratum(held_out: Packages) -> None:
    for packages in held_out.values():
        for package in packages:
            assert set(package.gold.stratum_counts()) == set(STRATA)
            assert all(package.gold.stratum_counts().values())


def test_e_has_long_gbp_schedules_with_continuation_headers_and_dated_revisions(
    held_out: Packages,
) -> None:
    for package in held_out["E"]:
        assert package.ir.workbook is not None
        schedules = [s for s in package.ir.workbook.sheets if s.name.startswith("Schedule")]
        assert 3 <= len(schedules) <= 5
        assert 60 <= len(package.gold.items) <= 200
        assert "long_table" in package.gold.tags
        assert {item.currency.value for item in package.gold.items if item.currency} == {"GBP"}
        headers = Counter(visible_texts(package))["Description of goods"]
        assert headers > len(schedules)  # header blocks repeat within the schedule sheets
        assert all(a.revision_num is None and a.effective_date for a in package.gold.amendments)


def test_f_has_stacked_headers_a_key_value_title_price_units_and_packs(
    held_out: Packages,
) -> None:
    for package in held_out["F"]:
        assert package.ir.workbook is not None
        main_sheet = package.ir.workbook.sheets[0]
        spans = [parse_range(ref) for ref in main_sheet.merged_ranges]
        assert any(last_row - first_row == 2 for first_row, _, last_row, _ in spans)
        texts = visible_texts(package)
        assert {"Currency", "CHF"} <= set(texts)
        assert any(re.fullmatch(r"per \d+", text) for text in texts)
        packs = [i for i in package.gold.items if i.sub_stratum == "pack_in_description"]
        assert packs
        assert all(f"pack of {i.pack_size} pcs" in i.source_description for i in packs)


def test_g_maps_dev_headers_confidently_onto_the_wrong_roles(held_out: Packages) -> None:
    vocabulary = dev_header_vocabulary()
    for package in held_out["G"]:
        maps = {entry.header: entry for entry in package.gold.header_maps}
        assert set(maps) == {"Qty", "Price", "Total"}
        for header, entry in maps.items():
            assert entry.dev_role in vocabulary[header]
            assert entry.dev_role != entry.true_role
        assert {"Units", "Net"} <= set(visible_texts(package))


def test_h_mixes_locales_and_targets_amendments_by_description(held_out: Packages) -> None:
    for package in held_out["H"]:
        currencies = {
            (item.anchor.sheet, item.currency.value)
            for item in package.gold.items
            if item.currency is not None and item.anchor.sheet.endswith("supply")
        }
        assert currencies == {("US supply", "USD"), ("EU supply", "EUR")}
        assert {a.target_kind for a in package.gold.amendments} == {"description"}
    subs = {i.sub_stratum for p in held_out["H"] for i in p.gold.items}
    assert {"m_meters", "m_per_thousand", "dimensioned_description"} <= subs


@pytest.mark.parametrize("seed", ["test-v1", "test-redraw-v1", "test"])
def test_sealed_seeds_are_refused(seed: str) -> None:
    with pytest.raises(ValueError, match="reserved"):
        check_seed(seed)
    assert main(["synth", "scratch", "--seed", seed, "--out", "unused"]) == 2


def test_no_product_or_generator_code_names_a_sealed_seed() -> None:
    sealed = re.compile(r"test(?:-redraw)?-v\d")
    sources = [*(REPO / "src").rglob("*.py"), *(REPO / "evals").rglob("*.py")]
    assert sources
    assert [p for p in sources if sealed.search(p.read_text())] == []
