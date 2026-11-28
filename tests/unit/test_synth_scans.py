"""The generated corpus passes the confidentiality and PII scans (SPEC §6.1, §9).

Covers every text the generator emits for dev, twins_dev, and throwaway
held-out packages: addenda, workbook XML parts, the built `DocumentIR`, and gold.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator

from doc_extract_eval.domain.canonical import canonical_json
from evals.synth.package import GeneratedPackage
from evals.synth.splits import DevSplit, binaries, pretty
from tools import scan_confidentiality, scan_secrets


def xlsx_texts(prefix: str, data: bytes) -> Iterator[tuple[str, str]]:
    archive = zipfile.ZipFile(io.BytesIO(data))
    for name in archive.namelist():
        yield f"{prefix}:{name}", archive.read(name).decode("utf-8")


def corpus(
    dev_split: DevSplit, held_out: dict[str, list[GeneratedPackage]]
) -> Iterator[tuple[str, str]]:
    for name, data in dev_split.gold_files().items():
        yield name, data.decode("utf-8")
    for name, data in binaries(dev_split.packages, dev_split.twins).items():
        if name.endswith(".xlsx"):
            yield from xlsx_texts(name, data)
        else:
            yield name, data.decode("utf-8")
    for package in (p for group in held_out.values() for p in group):
        package_id = package.gold.package_id
        yield f"{package_id}/gold.json", pretty(package.gold).decode("utf-8")
        yield f"{package_id}/document_ir.json", canonical_json(package.ir).decode("utf-8")
        yield from xlsx_texts(package_id, package.xlsx)


def test_generated_corpus_has_no_pii_or_secret_patterns(
    dev_split: DevSplit, held_out: dict[str, list[GeneratedPackage]]
) -> None:
    hits = [(name, scan_secrets.scan_text(text)) for name, text in corpus(dev_split, held_out)]
    assert [(name, found) for name, found in hits if found] == []


def test_generated_corpus_has_no_confidential_terms(
    dev_split: DevSplit, held_out: dict[str, list[GeneratedPackage]]
) -> None:
    denylist = scan_confidentiality.load_denylist(scan_confidentiality.DEFAULT_DENYLIST)
    texts = list(corpus(dev_split, held_out))
    assert len(texts) > 500
    hits = [(name, scan_confidentiality.scan_text(text, denylist)) for name, text in texts]
    assert [(name, found) for name, found in hits if found] == []
