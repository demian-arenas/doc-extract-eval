"""JSON Schema export for the product models of SPEC §2."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

from . import models as m

PRODUCT_MODELS: tuple[type[BaseModel], ...] = (
    m.CellRef,
    m.SpanRef,
    m.QuoteRef,
    m.CellIR,
    m.RowIR,
    m.SheetIR,
    m.WorkbookIR,
    m.TextDocIR,
    m.IngestionFinding,
    m.DocumentIR,
    m.Derivation,
    m.LineItem,
    m.AmendmentProposal,
    m.StageCost,
    m.RunConfig,
    m.DocumentRef,
    m.PackageRef,
    m.RowSignals,
    m.EscalationUnit,
    m.ReconciliationEntry,
    m.Disagreement,
    m.ExtractionResult,
    m.CostBlock,
    m.ExtractionRun,
    m.Usage,
    m.CassetteRecord,
)


def export_json_schemas(
    mode: Literal["validation", "serialization"] = "validation",
) -> dict[str, dict[str, Any]]:
    """Return the JSON Schema of every product model, keyed by model name."""
    return {model.__name__: model.model_json_schema(mode=mode) for model in PRODUCT_MODELS}
