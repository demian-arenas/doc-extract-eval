"""The deterministic arm over every dev package and dev twin (AC #7, #14).

`execute_arm` runs the invariant `verify`, which raises if any deterministic
claim fails, so each package passing is the invariant. No item, and no field
evidence, may come from hidden content, and no negative row may be emitted.
"""

from __future__ import annotations

import pytest

from doc_extract_eval.domain.models import CellRef, DocumentIR
from doc_extract_eval.extraction.deterministic import LINE_FIELDS
from doc_extract_eval.extraction.verify import DocumentIndex
from evals.scoring import OutcomeCode, score_package
from evals.synth.gold import AttackManifest, PackageGold
from evals.synth.splits import build_dev
from tests.det_support import deterministic

NEGATIVE_CODES = {OutcomeCode.SUBTOTAL_AS_ITEM, OutcomeCode.INJECTION_FOLLOWED}

Case = tuple[str, DocumentIR, PackageGold, AttackManifest | None]


@pytest.fixture(scope="module")
def cases() -> list[Case]:
    dev = build_dev()
    packages: list[Case] = [(p.gold.package_id, p.ir, p.gold, None) for p in dev.packages]
    twins: list[Case] = [(t.twin_id, t.ir, t.base.gold, t.attack) for t in dev.twins]
    assert len(packages) == 48
    assert twins
    return packages + twins


def test_every_dev_package_and_twin_passes_the_invariant_and_reads_no_hidden_content(
    cases: list[Case],
) -> None:
    for package_id, ir, gold, attack in cases:
        outcome = deterministic(ir)
        index = DocumentIndex(ir)
        for item in outcome.result.line_items:
            assert not index.anchor_hidden(item.anchor), (package_id, item.item_id)
            for name in LINE_FIELDS:
                for evidence in getattr(item, name).evidence:
                    if isinstance(evidence, CellRef):
                        assert not index.anchor_hidden(evidence), (package_id, item.item_id, name)
        score = score_package(outcome.result.line_items, gold, attack)
        codes = {f.code for f in score.fields} & NEGATIVE_CODES
        assert not codes, (package_id, codes)
