"""Provider-model routing, lineup roles, and router usage dialects (SPEC §5.5, §6.6)."""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import JsonValue

from doc_extract_eval.domain.models import Usage
from doc_extract_eval.llm.budget import cost_usd
from doc_extract_eval.llm.client import ProviderAuthError
from doc_extract_eval.llm.openai_compatible import OpenAICompatibleClient
from doc_extract_eval.llm.usage import openai_reports, openai_usage
from evals.cli import main
from evals.runner.pricing import PRICING, load_lineup, load_pricing
from evals.runner.probe import run_probe, usage_dialect
from tests.git_support import ROOT
from tests.llm_support import PRICING as FIXTURE_PRICING
from tests.llm_support import Scripted, make_request

ENTRY = """\
["{key}"]
input_per_1m = "0.15"
cached_input_per_1m = "0.03"
output_per_1m = "0.47"
source = "test fixture"
verified_on = "2026-11-28"
{extra}
"""


def pricing_file(tmp_path: Path, *tables: tuple[str, str]) -> Path:
    path = tmp_path / "pricing.toml"
    path.write_text("\n".join(ENTRY.format(key=k, extra=e) for k, e in tables), encoding="utf-8")
    return path


def test_provider_model_routes_the_request_but_never_enters_pricing_sha(tmp_path: Path) -> None:
    plain = load_pricing(pricing_file(tmp_path, ("small-flash", "")), "small-flash")
    routed_path = pricing_file(
        tmp_path, ("small-flash", 'provider_model = "vendor/small-flash"\nrole = "M2"')
    )
    routed = load_pricing(routed_path, "small-flash")
    assert routed.pricing.sha == plain.pricing.sha
    assert (plain.request_model, routed.request_model) == ("small-flash", "vendor/small-flash")
    assert routed.role == "M2"


def test_the_committed_m1_entry_keeps_its_pricing_sha_and_holds_role_m1() -> None:
    entry = load_pricing(ROOT / PRICING, "gpt-6-luna")
    assert entry.pricing.sha == "6682a5d5138ecde565b13186c72b881f62405802aa0ceb14af2b1c321d31b08d"
    assert entry.provider_model is None
    assert load_lineup(ROOT / PRICING)["M1"] == "gpt-6-luna"


@pytest.mark.parametrize(
    ("extra", "match"),
    [
        ('role = "M4"', "role must be one of"),
        ('provider_model = " "', "provider_model must not be empty"),
        ("provider_model = 3", "are text"),
    ],
)
def test_invalid_routing_keys_are_refused(tmp_path: Path, extra: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        load_pricing(pricing_file(tmp_path, ("small-flash", extra)), "small-flash")


def test_a_role_is_held_by_one_model_only(tmp_path: Path) -> None:
    path = pricing_file(tmp_path, ("a-model", 'role = "M2"'), ("b-model", 'role = "M2"'))
    with pytest.raises(ValueError, match="held by both"):
        load_lineup(path)


def test_the_client_sends_the_provider_model_and_keeps_its_clean_id() -> None:
    transport = Scripted([401])
    client = OpenAICompatibleClient(
        transport=transport,
        model="fixture-model",
        pricing=FIXTURE_PRICING,
        provider_model="vendor/fixture-model",
    )
    with pytest.raises(ProviderAuthError):
        client.complete(make_request())
    [request] = transport.requests
    assert json.loads(request.content)["model"] == "vendor/fixture-model"
    assert client.model == "fixture-model"


ROUTER_USAGE: dict[str, JsonValue] = {
    "prompt_tokens": 1000,
    "completion_tokens": 300,
    "total_tokens": 1300,
    "cost": 0.000142,
    "is_byok": False,
    "prompt_tokens_details": {"cached_tokens": 600, "audio_tokens": 0},
    "completion_tokens_details": {"reasoning_tokens": 120, "image_tokens": 0},
}


@pytest.mark.parametrize(
    ("usage", "expected", "reports"),
    [
        (ROUTER_USAGE, (1000, 600, 300, 120), (True, True)),
        (
            {**ROUTER_USAGE, "prompt_tokens_details": None, "completion_tokens_details": None},
            (1000, 0, 300, 0),
            (False, False),
        ),
        ({"prompt_tokens": 1000, "completion_tokens": 300}, (1000, 0, 300, 0), (False, False)),
        (
            {**ROUTER_USAGE, "prompt_tokens_details": {"cached_tokens": None}},
            (1000, 0, 300, 120),
            (True, True),
        ),
        (
            {**ROUTER_USAGE, "prompt_tokens_details": {"cached_tokens": 5000}},
            (1000, 1000, 300, 120),
            (True, True),
        ),
    ],
    ids=["openrouter", "null-details", "no-details", "null-cached", "cached-above-prompt"],
)
def test_router_usage_dialects_map_onto_openai_usage(
    usage: dict[str, JsonValue], expected: tuple[int, int, int, int], reports: tuple[bool, bool]
) -> None:
    body: dict[str, JsonValue] = {"usage": usage}
    mapped = openai_usage(body)
    assert mapped == Usage(
        prompt_tokens=expected[0],
        cached_prompt_tokens=expected[1],
        completion_tokens=expected[2],
        reasoning_tokens=expected[3],
    )
    assert cost_usd(mapped, FIXTURE_PRICING) >= Decimal(0)
    assert openai_reports(body) == reports


PROBE_FIXTURE = ROOT / "tests/fixtures/llm/probe__gpt-6-luna.jsonl.gz"


def test_probe_replays_the_committed_recording_offline(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    args = ["probe", "--model", "gpt-6-luna", "--replay", str(PROBE_FIXTURE), "--root", str(ROOT)]
    assert main(args) == 0
    probed = json.loads(capsys.readouterr().out)
    assert probed["model"] == probed["request_model"] == "gpt-6-luna"
    assert probed["outcome"] == "ok"
    assert probed["capabilities"] is not None
    for block in probed["usage_dialect"]:
        assert isinstance(block, dict)
        assert "prompt_tokens" in block


def test_probe_routes_through_the_provider_model_and_fails_closed_without_a_key(
    capsys: pytest.CaptureFixture[str],
) -> None:
    entry = replace(load_pricing(ROOT / PRICING, "gpt-6-luna"), provider_model="vendor/luna-6")
    transport = Scripted([401])
    with pytest.raises(ProviderAuthError):
        run_probe(
            entry, max_usd=Decimal("0.01"), live=(transport, "https://router.example/v1", None)
        )
    [request] = transport.requests
    assert json.loads(request.content)["model"] == "vendor/luna-6"
    assert "authorization" not in {k.lower() for k in request.headers}
    with pytest.raises(ValueError, match="exactly one"):
        run_probe(entry, max_usd=Decimal("0.01"))


def test_a_live_probe_needs_an_endpoint(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    assert main(["probe", "--model", "gpt-6-luna", "--root", str(ROOT)]) == 2
    assert "LLM_BASE_URL" in capsys.readouterr().out


def test_usage_dialect_keeps_numbers_and_drops_text() -> None:
    block: JsonValue = {"prompt_tokens": 7, "note": "x", "details": {"cached": None, "id": "y"}}
    assert usage_dialect(block) == {"details": {"cached": None}, "prompt_tokens": 7}


@pytest.mark.parametrize(
    ("model", "request_model", "fixture"),
    [
        ("qwen3.8-flash", "qwen/qwen3.8-flash", "probe__qwen3.8-flash.jsonl.gz"),
        (
            "gemini-3.1-flash-lite",
            "google/gemini-3.1-flash-lite",
            "probe__gemini-3.1-flash-lite.jsonl.gz",
        ),
        ("gemini-4-hydrogen", "google/gemini-4-hydrogen", "probe__gemini-4-hydrogen.jsonl.gz"),
    ],
)
def test_openrouter_probe_fixtures_replay_strict_json_schema_and_usage(
    model: str,
    request_model: str,
    fixture: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    path = ROOT / "tests/fixtures/llm" / fixture
    args = ["probe", "--model", model, "--replay", str(path), "--root", str(ROOT)]
    assert main(args) == 0
    probed = json.loads(capsys.readouterr().out)
    assert probed["model"] == model
    assert probed["request_model"] == request_model
    assert probed["outcome"] == "ok"
    assert probed["capabilities"]["strict_json_schema"] is True
    assert probed["capabilities"]["structured_output_mode"] == "json_schema"
    assert probed["capabilities"]["reports_cached_tokens"] is True
    assert probed["capabilities"]["reports_reasoning_tokens"] is True
    assert probed["models_returned"] == [request_model]
    assert len(probed["usage_dialect"]) >= 2


def test_openrouter_probe_fixture_exercises_reasoning_ceiling_retry() -> None:
    """Real recorded gemini-3.1-flash-lite probe hits length at 32 tokens and retries at 512."""
    from doc_extract_eval.llm.cassette import Cassette

    path = ROOT / "tests/fixtures/llm/probe__gemini-3.1-flash-lite.jsonl.gz"
    max_tokens: list[int] = []
    for record in Cassette.load(path):
        body = record.request.get("body")
        assert isinstance(body, dict)
        limit = body.get("max_completion_tokens")
        assert isinstance(limit, int)
        max_tokens.append(limit)
    assert sorted(max_tokens) == [32, 512, 2000]
