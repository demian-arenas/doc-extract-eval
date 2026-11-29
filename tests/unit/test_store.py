"""The filesystem run store (SPEC §7.3): content-addressed, atomic, per-run_id locking."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from doc_extract_eval.domain.models import (
    WORKBOOK_MEDIA_TYPE,
    CostBlock,
    DocumentRef,
    ExtractionResult,
    ExtractionRun,
    PackageRef,
    RunConfig,
    run_id_for,
)
from doc_extract_eval.store import RunNotFoundError, RunStore

SEMANTIC = "a" * 64


def make_run(budget: str = "0.25") -> ExtractionRun:
    config = RunConfig(
        arm="deterministic",
        provider_mode="deterministic",
        model_requested=None,
        framing="delimited",
        hidden_rendering="omit",
        budget_usd=Decimal(budget),
        repeat_index=0,
        limits_sha="b" * 64,
        rules_sha="c" * 64,
        gate_config_sha="d" * 64,
        prompt_sha=None,
        schema_sha=None,
        pricing_sha=None,
    )
    document = DocumentRef.model_validate(
        {"doc_id": "quote.xlsx", "media_type": WORKBOOK_MEDIA_TYPE, "byte_sha256": "e" * 64}
    )
    return ExtractionRun(
        run_id=run_id_for(SEMANTIC, config),
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        package=PackageRef(package_id="pkg_x", documents=(document,), semantic_sha256=SEMANTIC),
        config=config,
        status="succeeded",
        result=ExtractionResult(
            line_items=(),
            amendments=(),
            unconsumed_clauses=(),
            hidden_content=(),
            reconciliation=(),
            det_llm_disagreements=(),
            escalation_units=(),
            dropped_unrequested_items=0,
            row_signals=(),
        ),
        cost=CostBlock(
            stages=(), total_usd=Decimal(0), budget_usd=Decimal(budget), latency_source="live"
        ),
        models_returned=(),
    )


def test_a_stored_run_reads_back_identically_from_its_content_address(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs")
    run = make_run()
    assert store.find(run.run_id) is None
    store.put(run)
    assert store.get(run.run_id) == run
    assert sorted(p.name for p in (tmp_path / "runs").iterdir()) == [f"{run.run_id}.json"]


@pytest.mark.parametrize(
    "run_id",
    [
        "run_" + "0" * 31,
        "run_" + "G" * 32,
        "../etc/passwd",
        "run_" + "0" * 32 + "/../x",
        "run_" + "0" * 32 + ".json",
        "",
    ],
)
def test_unknown_or_malformed_ids_are_not_found_and_never_touch_paths(
    tmp_path: Path, run_id: str
) -> None:
    store = RunStore(tmp_path / "runs")
    with pytest.raises(RunNotFoundError) as raised:
        store.get(run_id)
    assert raised.value.code == "run.not_found"
    assert raised.value.http_status == 404
    assert store.find(run_id) is None


def test_put_is_atomic_and_leaves_no_temporary_files(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    run = make_run()
    store.put(run)
    store.put(run)  # an identical rewrite replaces the file in one step
    assert [p.name for p in tmp_path.iterdir()] == [f"{run.run_id}.json"]


def test_get_or_create_runs_the_factory_once_under_concurrency(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    run = make_run()
    calls: list[int] = []
    start = threading.Barrier(8)
    outcomes: list[bool] = []

    def factory() -> ExtractionRun:
        calls.append(1)
        return run

    def worker() -> None:
        start.wait()
        _, created = store.get_or_create(run.run_id, factory)
        outcomes.append(created)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(calls) == 1
    assert sorted(outcomes) == [False] * 7 + [True]


def test_a_factory_result_must_match_the_requested_id(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    with pytest.raises(ValueError, match="run_id"):
        store.get_or_create("run_" + "0" * 32, make_run)
