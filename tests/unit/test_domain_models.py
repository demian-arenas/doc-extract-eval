"""Product model contracts (SPEC §2): frozen, closed, exact decimals, derived fields."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from doc_extract_eval.domain.canonical import canonical_json, pricing_sha, sha256_hex
from doc_extract_eval.domain.enums import AbstainReason, AmendmentOp, DerivationKind
from doc_extract_eval.domain.models import (
    AmendmentProposal,
    CassetteRecord,
    CellIR,
    CellRef,
    CostBlock,
    Dec,
    Derivation,
    DocumentRef,
    ExtractionResult,
    ExtractionRun,
    FieldValue,
    PackageRef,
    QuoteRef,
    RunConfig,
    SpanRef,
    StageCost,
    Usage,
    cassette_key,
    proposal_id_for,
    run_id_for,
)
from doc_extract_eval.domain.schema import PRODUCT_MODELS, export_json_schemas
from evals.schemas import (
    ArmMetrics,
    BenchEnvironment,
    BenchmarkReport,
    BootstrapParams,
    Contrast,
    EvalReport,
    LatencySummary,
    Metrics,
    Stamp,
)

SHA = sha256_hex(b"x")
WHEN = datetime(2026, 11, 27, tzinfo=UTC)


def run_config(arm: str = "hybrid_verified", **overrides: Any) -> RunConfig:
    deterministic = arm == "deterministic"
    rule_free = arm in {"llm_only", "llm_only_verified"}
    data: dict[str, Any] = {
        "arm": arm,
        "provider_mode": "deterministic" if deterministic else "replay",
        "model_requested": None if deterministic else "gpt-6-luna",
        "framing": "delimited",
        "hidden_rendering": "omit",
        "budget_usd": "0.25",
        "repeat_index": 0,
        "limits_sha": SHA,
        "rules_sha": None if rule_free else SHA,
        "gate_config_sha": None if rule_free else SHA,
        "prompt_sha": None if deterministic else SHA,
        "schema_sha": None if deterministic else SHA,
        "pricing_sha": None if deterministic else SHA,
    }
    data.update(overrides)
    return RunConfig.model_validate(data)


def proposal(**overrides: Any) -> AmendmentProposal:
    data: dict[str, Any] = {
        "source": "llm",
        "addendum_doc_id": "addendum-1.txt",
        "evidence": [{"kind": "quote", "doc_id": "addendum-1.txt", "quote": "new quantity 120"}],
        "target_line_no": "4",
        "target_sku": None,
        "target_description_quote": None,
        "op": "SET_QUANTITY",
        "operand": "120",
        "discount_mode": None,
        "effective_date": "2026-03-04",
        "revision_num": 2,
        "status": "proposed",
        "reject_reason": None,
    }
    data.update(overrides)
    data.setdefault("proposal_id", proposal_id_for(data))
    return AmendmentProposal.model_validate(data)


def cell_field(value: str | None) -> FieldValue[str]:
    return FieldValue[str](
        value=value,
        status="extracted" if value is not None else "abstained",
        source="deterministic",
        evidence=(CellRef(doc_id="quote.xlsx", sheet="Quote", cell="B7"),) if value else (),
        derivation=None,
        abstain_reason=None if value is not None else AbstainReason.NOT_IN_SOURCE,
        proposed_value=None,
    )


def extraction_run() -> ExtractionRun:
    config = run_config()
    package = PackageRef(
        package_id="dev-A-01",
        documents=(DocumentRef(doc_id="addendum-1.txt", media_type="text/plain", byte_sha256=SHA),),
        semantic_sha256=SHA,
    )
    result = ExtractionResult(
        line_items=(),
        amendments=(),
        unconsumed_clauses=(),
        hidden_content=(),
        reconciliation=(),
        det_llm_disagreements=(),
        escalation_units=(),
        dropped_unrequested_items=0,
        row_signals=(),
    )
    stage = StageCost(
        stage="llm",
        latency_ms=5,
        llm_calls=1,
        prompt_tokens=10,
        cached_prompt_tokens=0,
        completion_tokens=3,
        reasoning_tokens=0,
        usd=Decimal("0.0001"),
    )
    return ExtractionRun(
        run_id=run_id_for(SHA, config),
        created_at=WHEN,
        package=package,
        config=config,
        status="succeeded",
        result=result,
        cost=CostBlock(
            stages=(stage,),
            total_usd=Decimal("0.0001"),
            budget_usd=Decimal("0.25"),
            latency_source="recorded",
        ),
        models_returned=("gpt-6-luna",),
    )


def stamp() -> Stamp:
    return Stamp(
        git_commit="0" * 40,
        git_dirty=False,
        dataset_manifest_sha=SHA,
        sealed_test_manifest_sha="TBD",
        prompt_sha=SHA,
        schema_sha=SHA,
        rules_sha=None,
        gate_config_sha=None,
        scorer_version="1.0.0",
        provider_mode="replay",
        recorded_from="live",
        model_requested="gpt-6-luna",
        models_returned=("gpt-6-luna",),
        provider_capabilities={"strict_json_schema": True},
        pricing_sha=SHA,
        cost_usd=Decimal("0.0685"),
        n_packages=20,
        n_gold_items=300,
        n_negatives=90,
        n_llm_calls=20,
        latency_ms=LatencySummary(p50=900, p95=2100, max=3000),
        bootstrap=BootstrapParams(B=2000, seed=20261127),
        python="3.12.11",
        platform="linux-x86_64",
        uv_lock_sha=SHA,
        reproducible_offline=True,
        created_at=WHEN,
    )


def examples() -> list[BaseModel]:
    """One valid instance of every product and evaluation model."""
    run = extraction_run()
    blocks: dict[str, Any] = {
        name: {} for name in ArmMetrics.model_fields if name != "model_config"
    }
    eval_report = EvalReport(
        report_id="r1",
        stamp=stamp(),
        split="pilot",
        metrics=Metrics(arms={"llm_only": ArmMetrics(**blocks)}),
        contrasts=(
            Contrast(
                hypothesis_id="H1",
                a="hybrid_verified",
                b="llm_only",
                delta=Decimal("-0.004"),
                ci95=(Decimal("-0.011"), Decimal("0.003")),
                p_perm=Decimal("0.01"),
                p_holm=Decimal("0.04"),
                verdict="confirmed",
            ),
        ),
    )
    bench = BenchmarkReport(
        report_id="bench",
        stamp=stamp(),
        environment=BenchEnvironment(
            hardware="arm64", os="darwin", python="3.12", expat="2.6", zlib="1.3"
        ),
        measurements=(),
    )
    cassette = CassetteRecord(
        schema_version=1,
        key=cassette_key({"model": "gpt-6-luna"}, 0),
        request={"endpoint": "/chat/completions", "body": {"model": "gpt-6-luna"}},
        response={"status_code": 200, "body": {}},
        model_returned="gpt-6-luna",
        usage=Usage(
            prompt_tokens=1, cached_prompt_tokens=0, completion_tokens=1, reasoning_tokens=0
        ),
        cost_usd=Decimal("0.000001"),
        pricing_sha=SHA,
        latency_ms=12,
        attempt=1,
        repeat_index=0,
        recorded_at=WHEN,
    )
    cell = CellIR(
        ref="B7", row=7, col=2, kind="number", lexical="12.50", formula=None,
        formula_state="none", num_fmt_id=4, format_code="#,##0.00", comment=None,
    )  # fmt: skip
    return [
        run, run.config, run.package, run.result, run.cost, *run.cost.stages, cassette, cell,
        proposal(), cell_field("FX-20417"), eval_report, eval_report.stamp, bench,
    ]  # fmt: skip


@pytest.mark.parametrize("model", [*PRODUCT_MODELS, EvalReport, BenchmarkReport, Stamp, Metrics])
def test_every_model_is_frozen_and_closed(model: type[BaseModel]) -> None:
    assert model.model_config.get("frozen") is True
    assert model.model_config.get("extra") == "forbid"


@pytest.mark.parametrize("instance", examples(), ids=lambda m: type(m).__name__)
def test_instances_reject_unknown_fields_and_mutation(instance: BaseModel) -> None:
    data = json.loads(instance.model_dump_json())
    data.pop("verifier", None)  # derived; never an input
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        type(instance).model_validate({**data, "unexpected": 1})
    first_field = next(iter(type(instance).model_fields))
    with pytest.raises(ValidationError, match="frozen"):
        setattr(instance, first_field, getattr(instance, first_field))


@pytest.mark.parametrize("instance", examples(), ids=lambda m: type(m).__name__)
def test_instances_round_trip_through_canonical_json(instance: BaseModel) -> None:
    again = type(instance).model_validate_json(canonical_json(instance))
    assert again == instance
    assert canonical_json(again) == canonical_json(instance)


def test_decimals_serialize_as_canonical_json_strings() -> None:
    field = FieldValue[Dec](
        value=Decimal("12.5000"),
        status="extracted",
        source="deterministic",
        evidence=(CellRef(doc_id="quote.xlsx", sheet="Quote", cell="E7"),),
        derivation=None,
        abstain_reason=None,
        proposed_value=None,
    )
    assert json.loads(field.model_dump_json())["value"] == "12.5"
    assert b'"value":"12.5"' in canonical_json(field)


@pytest.mark.parametrize("bad", [0.1, True, "NaN", "Infinity", "1,5", "twelve"])
def test_decimal_fields_reject_floats_and_non_numbers(bad: object) -> None:
    with pytest.raises(ValidationError):
        StageCost(
            stage="llm", latency_ms=0, llm_calls=0, prompt_tokens=0, cached_prompt_tokens=0,
            completion_tokens=0, reasoning_tokens=0, usd=bad,  # type: ignore[arg-type]
        )  # fmt: skip


def test_canonical_json_rejects_floats() -> None:
    with pytest.raises(TypeError, match="floats"):
        canonical_json({"price": 0.1})


@pytest.mark.parametrize(
    ("arm", "verifier"),
    [
        ("deterministic", False),
        ("llm_only", False),
        ("llm_only_verified", True),
        ("hybrid", False),
        ("hybrid_verified", True),
    ],
)
def test_verifier_is_derived_from_arm(arm: str, verifier: bool) -> None:
    config = run_config(arm)
    assert config.verifier is verifier
    assert json.loads(config.model_dump_json())["verifier"] is verifier


@pytest.mark.parametrize("supplied", [True, False])
def test_verifier_cannot_be_supplied_as_input(supplied: bool) -> None:
    with pytest.raises(ValidationError, match="derived from arm"):
        run_config("hybrid_verified", verifier=supplied)
    with pytest.raises(ValidationError, match="derived from arm"):
        run_config("llm_only", verifier=supplied)


def test_serialized_verifier_must_agree_with_arm() -> None:
    data = json.loads(run_config("llm_only").model_dump_json())
    assert RunConfig.model_validate_json(json.dumps(data)).verifier is False
    data["verifier"] = True
    with pytest.raises(ValidationError, match="contradicts arm"):
        RunConfig.model_validate_json(json.dumps(data))


@pytest.mark.parametrize(
    ("arm", "overrides", "message"),
    [
        ("llm_only", {"provider_mode": "deterministic"}, "replay or live"),
        ("deterministic", {"model_requested": "gpt-6-luna"}, "model_requested"),
        ("llm_only", {"rules_sha": SHA}, "rules_sha"),
        ("hybrid", {"gate_config_sha": None}, "gate_config_sha"),
        ("deterministic", {"prompt_sha": SHA}, "prompt_sha"),
        ("hybrid", {"pricing_sha": None}, "pricing_sha"),
    ],
)
def test_run_config_invariants(arm: str, overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        run_config(arm, **overrides)


def test_run_id_is_the_content_address_of_package_and_config() -> None:
    run = extraction_run()
    assert run.run_id == run_id_for(run.package.semantic_sha256, run.config)
    assert run_id_for(SHA, run_config(repeat_index=1)) != run.run_id
    data = json.loads(run.model_dump_json())
    data["run_id"] = "run_" + "0" * 32
    with pytest.raises(ValidationError, match="content address"):
        ExtractionRun.model_validate_json(json.dumps(data))


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"value": None, "abstain_reason": None, "status": "abstained", "evidence": ()}, "abstain"),
        ({"status": "abstained"}, "abstained"),
        ({"evidence": ()}, "evidence"),
        ({"proposed_value": "X"}, "proposed_value"),
        ({"evidence": (QuoteRef(doc_id="a.txt", quote="FX"),)}, "QuoteRef"),
        (
            {"derivation": Derivation(kind=DerivationKind.IDENTITY, roles=("source", "source"))},
            "roles",
        ),
    ],
)  # fmt: skip
def test_field_value_invariants(kwargs: dict[str, Any], message: str) -> None:
    base: dict[str, Any] = {
        "value": "FX-20417",
        "status": "extracted",
        "source": "deterministic",
        "evidence": (CellRef(doc_id="quote.xlsx", sheet="Quote", cell="B7"),),
        "derivation": None,
        "abstain_reason": None,
        "proposed_value": None,
    }
    with pytest.raises(ValidationError, match=message):
        FieldValue[str](**{**base, **kwargs})


def test_citation_downgrade_keeps_proposed_value_and_evidence() -> None:
    field = FieldValue[str](
        value=None,
        status="abstained",
        source="llm",
        evidence=(QuoteRef(doc_id="addendum-1.txt", quote="FX-20417"),),
        derivation=None,
        abstain_reason=AbstainReason.CITATION_MISMATCH,
        proposed_value="FX-20417",
    )
    assert field.proposed_value == "FX-20417"


def test_derivation_roles_must_fit_their_kind() -> None:
    Derivation(kind=DerivationKind.PRICE_BASIS, roles=("price", "basis"))
    with pytest.raises(ValidationError, match="takes roles"):
        Derivation(kind=DerivationKind.PRICE_BASIS, roles=("pack_size",))


def test_amendment_proposal_operand_typing_and_targets() -> None:
    assert proposal().operand == Decimal("120")
    substitute = proposal(op="SUBSTITUTE_ITEM", operand="FX-20455")
    assert substitute.operand == "FX-20455"
    assert proposal(op="DELETE_LINE", operand=None).operand is None
    with pytest.raises(ValidationError, match="DELETE_LINE"):
        proposal(op="DELETE_LINE", operand="1")
    with pytest.raises(ValidationError, match="exactly one of"):
        proposal(target_sku="FX-20417")
    with pytest.raises(ValidationError, match="discount_mode"):
        proposal(op="APPLY_DISCOUNT", operand="5")
    with pytest.raises(ValidationError, match="reject_reason"):
        proposal(status="rejected")


def test_amendment_proposal_id_is_content_addressed_and_stable_across_status() -> None:
    proposed = proposal()
    applied = proposal(status="applied", proposal_id=proposed.proposal_id)
    assert applied.proposal_id == proposed.proposal_id
    with pytest.raises(ValidationError, match="proposal_id"):
        proposal(operand="121", proposal_id=proposed.proposal_id)


def test_amendment_proposal_evidence_never_cites_cells() -> None:
    cell = {"kind": "cell", "doc_id": "addendum-1.txt", "sheet": "Quote", "cell": "B7"}
    with pytest.raises(ValidationError):
        proposal(evidence=[cell])


def test_amendment_proposal_round_trips_dates() -> None:
    again = AmendmentProposal.model_validate_json(proposal().model_dump_json())
    assert again.effective_date == date(2026, 3, 4)
    assert again.op is AmendmentOp.SET_QUANTITY


def test_spans_and_cells_validate_their_shape() -> None:
    with pytest.raises(ValidationError):
        SpanRef(doc_id="a.txt", start=5, end=5)
    with pytest.raises(ValidationError):
        CellRef(doc_id="dir/quote.xlsx", sheet="Quote", cell="B7")
    with pytest.raises(ValidationError):
        CellRef(doc_id="quote.xlsx", sheet="Quote", cell="b7")


def test_cell_ir_lexical_follows_formula_state() -> None:
    base: dict[str, Any] = {
        "ref": "F7", "row": 7, "col": 6, "kind": "number", "formula": "D7*E7",
        "num_fmt_id": 0, "format_code": "General", "comment": None,
    }  # fmt: skip
    CellIR(**base, lexical=None, formula_state="uncached")
    with pytest.raises(ValidationError, match="uncached"):
        CellIR(**base, lexical="184.5", formula_state="uncached")
    with pytest.raises(ValidationError, match="uncached"):
        CellIR(**base, lexical=None, formula_state="cached")
    with pytest.raises(ValidationError, match="ref"):
        CellIR(**{**base, "ref": "F8"}, lexical="1", formula_state="cached")


def test_pricing_sha_hashes_values_not_spellings() -> None:
    a = pricing_sha("gpt-6-luna", Decimal("0.10"), Decimal("0.025"), Decimal("0.50"))
    b = pricing_sha("gpt-6-luna", Decimal("0.1"), Decimal("0.0250"), Decimal("0.5"))
    assert a == b
    assert a != pricing_sha("gpt-6-luna", Decimal("0.10"), Decimal("0.025"), Decimal("0.51"))
    assert a != pricing_sha("qwen3.8-flash", Decimal("0.10"), Decimal("0.025"), Decimal("0.50"))


def test_json_schemas_export_for_every_product_model() -> None:
    schemas = export_json_schemas()
    assert set(schemas) == {model.__name__ for model in PRODUCT_MODELS}
    usd = schemas["StageCost"]["properties"]["usd"]
    assert usd["type"] == "string"
    assert "pattern" in usd
    assert "verifier" not in schemas["RunConfig"]["properties"]
    assert "verifier" in export_json_schemas("serialization")["RunConfig"]["properties"]
    assert schemas["RunConfig"]["additionalProperties"] is False
