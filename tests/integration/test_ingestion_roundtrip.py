"""Ingesting the written dev `.xlsx` and addenda reproduces the generator's IR (AC #6)."""

from __future__ import annotations

from doc_extract_eval.domain.models import DocumentIR
from doc_extract_eval.ingestion import IngestionLimits, InputFile, ingest_package
from evals.synth.model import PackageModel
from evals.synth.perf import padding_packages
from evals.synth.splits import DevSplit
from evals.synth.xlsx import write_xlsx


def ingested(model: PackageModel, xlsx: bytes, limits: IngestionLimits) -> DocumentIR:
    files = [InputFile(model.workbook.doc_id, xlsx)]
    files += [InputFile(name, data) for name, data in model.text_bytes().items()]
    return ingest_package(files, limits)


def mismatches(pairs: list[tuple[str, DocumentIR, DocumentIR]]) -> list[str]:
    """Labels whose ingested IR differs from the generator's in hash, findings, or texts."""
    return [
        label
        for label, got, want in pairs
        if (got.semantic_sha256, got.findings, got.texts)
        != (want.semantic_sha256, want.findings, want.texts)
    ]


def test_every_dev_package_and_twin_round_trips(dev_split: DevSplit) -> None:
    limits = IngestionLimits()
    pairs = [
        (p.model.package_id, ingested(p.model, p.xlsx, limits), p.ir) for p in dev_split.packages
    ]
    pairs += [
        (t.model.package_id, ingested(t.model, t.xlsx, limits), t.ir) for t in dev_split.twins
    ]
    assert len(dev_split.packages) == 48
    assert len(dev_split.twins) == 20
    assert mismatches(pairs) == []


def test_padding_never_changes_the_semantic_hash() -> None:
    limits = IngestionLimits(max_compression_ratio=1000)  # the 100x styles part exceeds 200:1
    hashes = set()
    for model in padding_packages():
        xlsx = write_xlsx(model)
        ir = ingested(model, xlsx, limits)
        assert ir.semantic_sha256 == model.document_ir(xlsx).semantic_sha256
        hashes.add(ir.semantic_sha256)
    assert len(hashes) == 1
