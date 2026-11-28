"""Record the M1 adapter fixtures against the real provider (`-m live`, never in CI).

    LLM_BASE_URL=... LLM_API_KEY=... uv run pytest -m live tests/live --max-usd 0.10

Each scenario of `tests.adapter_fixtures` runs once through a recording transport
under one session-wide budget guard, and its cassette is saved to
`tests/fixtures/llm/` after every new record. A fixture that exists is never
re-recorded; delete it to record it again. After recording, the scenario is replayed from the saved
cassette and must reproduce the live outcome exactly (record→replay).
"""

from __future__ import annotations

import os
from decimal import Decimal, InvalidOperation

import httpx
import pytest

from doc_extract_eval.extraction.pipeline import ArmOutcome
from doc_extract_eval.llm.budget import BudgetGuard
from doc_extract_eval.llm.cassette import Cassette, RecordingTransport, ReplayTransport
from doc_extract_eval.llm.client import LlmResponse
from tests.adapter_fixtures import SCENARIOS, fixture_path, m1_client, m1_entry

pytestmark = pytest.mark.live


@pytest.fixture(scope="session")
def session_budget(request: pytest.FixtureRequest) -> BudgetGuard:
    raw = request.config.getoption("--max-usd")
    try:
        cap = Decimal(raw) if raw is not None else None
    except InvalidOperation:
        cap = None
    if cap is None or not cap.is_finite() or cap < 0:
        pytest.fail("live tests need --max-usd with a non-negative USD amount")
    return BudgetGuard(cap)


@pytest.fixture(scope="session")
def endpoint() -> tuple[str, str]:
    base_url, api_key = os.environ.get("LLM_BASE_URL"), os.environ.get("LLM_API_KEY")
    if not base_url or not api_key:
        pytest.fail("live tests need LLM_BASE_URL and LLM_API_KEY in the environment")
    return base_url, api_key


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_record_fixture(name: str, session_budget: BudgetGuard, endpoint: tuple[str, str]) -> None:
    path = fixture_path(name)
    if path.exists():
        pytest.skip(f"{path.name} is already recorded; delete it to record it again")
    cassette = Cassette()
    recorder = RecordingTransport(
        httpx.HTTPTransport(), cassette, m1_entry().pricing, persist_to=path
    )
    base_url, api_key = endpoint
    live = SCENARIOS[name](
        m1_client(recorder, base_url=base_url, api_key=api_key), (session_budget,)
    )
    spent = sum((record.cost_usd for record in cassette), Decimal(0))
    print(f"{path.name}: {len(cassette)} records, {spent} USD")
    replayed = SCENARIOS[name](m1_client(ReplayTransport(path)), ())
    assert _comparable(replayed) == _comparable(live)


def _comparable(outcome: object) -> object:
    """Drop measured latency, which differs between live and replay by design."""
    if isinstance(outcome, list):
        return [_comparable(o) for o in outcome]
    if isinstance(outcome, LlmResponse):
        calls = [(c.kind, c.status_code, c.attempts, c.usage, c.cost_usd) for c in outcome.calls]
        return outcome.outcome, outcome.payload, calls
    assert isinstance(outcome, ArmOutcome)
    return outcome.result, outcome.status, outcome.models_returned
