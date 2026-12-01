"""Pinned ExtractBench ``q60_strict_clean`` manifest, selector, and screen (SPEC §6.7).

The selector filters ExtractBench documents through the four deterministic gates:

1. Strict born-digital usable text layer: ``pypdf`` parses cleanly, ``n_pages > 0``,
   mean non-whitespace chars/page >= 100, >= 80% of pages have >= 50 non-whitespace
   chars, and zero ``perception:P1/P2/P3`` tags.
2. Schema contains at least one repeating array of objects (resolving ``$defs`` /
   ``definitions`` / ``$ref`` / ``anyOf`` / ``oneOf`` / ``allOf``).
3. Confidentiality screen: zero hits against the salted-hash denylist
   (``evals/external/screen_denylist.json``, ``tools/denylist.json``
   ``forbidden_domain`` entries, both committed without entries, and the local
   ``DEE_LOCAL_DENYLIST`` terms that carry the actual screen) over ID,
   path, PDF page text, ``data_schema``, and ``expected_output``.
4. Basic PII screen: zero hits for email, dashed SSN, US phone, or EIN/TIN over
   the same fields.

Manifest identity is ``sha256("\\n".join(sorted(doc_ids)).encode("utf-8"))``.
For ``q60_strict_clean`` this reproduces
``7129342f39426712f82a9e534ad19ca5b70ed3b89d721cd49a3f12d2e7e34b64``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from doc_extract_eval.domain.models import DomainModel, PositiveInt, Sha256Hex
from tools.scan_confidentiality import (
    DEFAULT_DENYLIST,
    LOCAL_DENYLIST_ENV,
    Denylist,
    add_local_terms,
    load_denylist,
)
from tools.scan_confidentiality import scan_text as scan_confidentiality_text

PINNED_DATASET_REPO = "llamaindex/ExtractBench"
PINNED_DATASET_REVISION = "cf8568882e56774bc550a58e054d88620176eb27"
PINNED_SCORER_REPO = "run-llama/ExtractBench"
PINNED_SCORER_REVISION = "8167af18904f2d4363c5e0a927cdaa5a472cc986"
PINNED_SCORER_PACKAGE = "llama-extract-bench==1.0.0"
PINNED_LICENSE = "Apache-2.0"
PINNED_MANIFEST_ID = "q60_strict_clean"
PINNED_MANIFEST_SHA256 = "7129342f39426712f82a9e534ad19ca5b70ed3b89d721cd49a3f12d2e7e34b64"

DEFAULT_MANIFEST = Path("evals/external/q60_strict_clean.json")
EXTERNAL_DENYLIST = Path("evals/external/screen_denylist.json")
DEFAULT_DATA_DIR = Path("data/external/extractbench")
DEFAULT_CASSETTE_DIR = Path("evals/cassettes/external")

MIN_MEAN_CHARS_PER_PAGE = 100.0
MIN_PAGE_CHARS = 50
MIN_FRAC_PAGES_GE_50 = 0.8

_WS = re.compile(r"\s+")

PII_PATTERNS: dict[str, re.Pattern[str]] = {
    "email": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    "ssn_dashed": re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b"),
    "phone_us": re.compile(r"(?<!\d)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?!\d)"),
    "ein_tin": re.compile(r"\b(?:EIN|TIN|FEIN|Tax\s*ID)\s*[:#]?\s*\d{2}-\d{7}\b", re.IGNORECASE),
}


class ManifestIntegrityError(ValueError):
    """The committed external manifest does not match its pinned revision or SHA-256."""


class ExternalDocEntry(DomainModel):
    """One pinned ExtractBench document entry (IDs, paths, and SHA-256s only; zero content)."""

    id: str
    split: Literal["short", "medium", "long"]
    domain: str
    source: Literal["real", "synthetic"]
    n_pages: PositiveInt
    pdf_path: str
    pdf_sha256: Sha256Hex
    test_json_path: str
    test_json_sha256: Sha256Hex


class ExternalManifest(DomainModel):
    """Committed ``q60_strict_clean`` manifest."""

    schema_version: Literal[1]
    manifest_id: str
    dataset_repo: str
    dataset_revision: str
    scorer_repo: str
    scorer_revision: str
    scorer_package: str
    license: str
    manifest_sha256: Sha256Hex
    n_documents: PositiveInt
    documents: tuple[ExternalDocEntry, ...] = Field(min_length=1)


@dataclass(frozen=True)
class ScreenHit:
    """One confidentiality or PII hit (never carries the matched text)."""

    doc_id: str
    source: str
    category: str

    def __str__(self) -> str:
        return f"{self.doc_id} ({self.source}): {self.category}"


@dataclass(frozen=True)
class CandidateDocument:
    """In-memory view of one ExtractBench document for deterministic selection."""

    doc_id: str
    pdf_rel_path: str
    tags: Sequence[str]
    data_schema: Mapping[str, Any]
    data_schema_text: str
    expected_output_text: str
    page_texts: Sequence[str] | None  # None when pypdf failed to parse


@dataclass(frozen=True)
class SelectionResult:
    """Funnel counts and exact qualifying document IDs."""

    total: int
    strict_born_digital: int
    array_bearing: int
    post_confidentiality: int
    qualifying_ids: tuple[str, ...]
    manifest_sha256: str


def manifest_sha256(doc_ids: Iterable[str]) -> str:
    """SHA-256 of the sorted qualifying document IDs joined by ``"\\n"``."""
    ordered = sorted(doc_ids)
    return hashlib.sha256("\n".join(ordered).encode("utf-8")).hexdigest()


def load_manifest(path: Path, *, verify_pinned: bool = True) -> ExternalManifest:
    """Load and verify the committed ``q60_strict_clean`` manifest."""
    data = json.loads(path.read_bytes())
    manifest = ExternalManifest.model_validate(data)
    ids = [doc.id for doc in manifest.documents]
    if len(set(ids)) != len(ids):
        raise ManifestIntegrityError(f"{path}: duplicate document IDs in manifest")
    if ids != sorted(ids):
        raise ManifestIntegrityError(f"{path}: documents must be sorted by id")
    if manifest.n_documents != len(ids):
        raise ManifestIntegrityError(
            f"{path}: n_documents={manifest.n_documents} does not match len(documents)={len(ids)}"
        )
    computed = manifest_sha256(ids)
    if computed != manifest.manifest_sha256:
        raise ManifestIntegrityError(
            f"{path}: manifest_sha256 {manifest.manifest_sha256} != computed {computed}"
        )
    if verify_pinned:
        if manifest.dataset_repo != PINNED_DATASET_REPO:
            raise ManifestIntegrityError(
                f"{path}: unexpected dataset_repo {manifest.dataset_repo!r}"
            )
        if manifest.dataset_revision != PINNED_DATASET_REVISION:
            raise ManifestIntegrityError(
                f"{path}: unexpected dataset_revision {manifest.dataset_revision!r}"
            )
        if computed != PINNED_MANIFEST_SHA256:
            raise ManifestIntegrityError(
                f"{path}: computed manifest SHA-256 {computed} != pinned {PINNED_MANIFEST_SHA256}"
            )
    return manifest


def load_external_denylist(root: Path | None = None) -> Denylist:
    """Load salted confidentiality hashes for external-corpus screening.

    Combines ``evals/external/screen_denylist.json`` (salt plus any category
    entries; committed empty), the ``forbidden_domain`` entries of
    ``tools/denylist.json`` (committed empty), and the local terms named by
    ``DEE_LOCAL_DENYLIST``, which hold the sensitive vocabulary.
    """
    base = root if root is not None else Path(__file__).resolve().parents[2]
    ext_path = base / EXTERNAL_DENYLIST
    ext_dl = load_denylist(ext_path)
    entries = dict(ext_dl.entries)

    repo_dl_path = base / "tools" / "denylist.json"
    if not repo_dl_path.is_file():
        repo_dl_path = DEFAULT_DENYLIST
    if repo_dl_path.is_file():
        repo_dl = load_denylist(repo_dl_path)
        if repo_dl.salt == ext_dl.salt:
            for digest, category in repo_dl.entries.items():
                if category == "forbidden_domain" and digest not in entries:
                    entries[digest] = category

    combined = Denylist(salt=ext_dl.salt, entries=entries)
    local_path = os.environ.get(LOCAL_DENYLIST_ENV)
    if local_path:
        add_local_terms(combined, Path(local_path))
    return combined


def _resolve_ref(node: Mapping[str, Any], defs: Mapping[str, Any]) -> Mapping[str, Any]:
    ref = node.get("$ref")
    if isinstance(ref, str):
        if ref.startswith("#/$defs/"):
            target = defs.get(ref.removeprefix("#/$defs/"))
            if isinstance(target, Mapping):
                return target
        if ref.startswith("#/definitions/"):
            target = defs.get(ref.removeprefix("#/definitions/"))
            if isinstance(target, Mapping):
                return target
    return node


def has_array_of_objects(schema: Mapping[str, Any]) -> bool:
    """Whether ``schema`` defines at least one repeating array whose items are objects."""
    raw_defs = schema.get("$defs") or schema.get("definitions")
    defs: Mapping[str, Any] = raw_defs if isinstance(raw_defs, Mapping) else {}
    visited: set[int] = set()

    def walk(node: Any) -> bool:
        if not isinstance(node, Mapping):
            return False
        node_id = id(node)
        if node_id in visited:
            return False
        visited.add(node_id)
        resolved = _resolve_ref(node, defs)
        for kw in ("anyOf", "oneOf", "allOf"):
            branches = resolved.get(kw)
            if isinstance(branches, list) and any(walk(branch) for branch in branches):
                return True
        node_type = resolved.get("type")
        is_array = node_type == "array" or (isinstance(node_type, list) and "array" in node_type)
        if is_array:
            items = resolved.get("items")
            if isinstance(items, Mapping):
                resolved_items = _resolve_ref(items, defs)
                item_type = resolved_items.get("type")
                if "properties" in resolved_items or item_type == "object":
                    return True
                if walk(resolved_items):
                    return True
        props = resolved.get("properties")
        return bool(isinstance(props, Mapping) and any(walk(sub) for sub in props.values()))

    return walk(schema)


def is_strict_born_digital(tags: Sequence[str], page_texts: Sequence[str] | None) -> bool:
    """Born-digital text-layer gate matching S3 exactly."""
    if page_texts is None or not page_texts:
        return False
    if any(tag.startswith("perception:") for tag in tags):
        return False
    page_chars = [len(_WS.sub("", text)) for text in page_texts]
    n_pages = len(page_chars)
    mean_chars = round(sum(page_chars) / n_pages, 1)
    frac_ge_50 = round(sum(1 for count in page_chars if count >= MIN_PAGE_CHARS) / n_pages, 3)
    return mean_chars >= MIN_MEAN_CHARS_PER_PAGE and frac_ge_50 >= MIN_FRAC_PAGES_GE_50


def screen_text_blob(text: str, denylist: Denylist) -> tuple[set[str], set[str]]:
    """Return ``(confidentiality_categories, pii_categories)`` found in ``text``."""
    if not text:
        return set(), set()
    conf = {category for _, category in scan_confidentiality_text(text, denylist)}
    pii = {name for name, pattern in PII_PATTERNS.items() if pattern.search(text)}
    return conf, pii


def screen_document(
    *,
    doc_id: str,
    pdf_rel_path: str,
    page_texts: Sequence[str],
    data_schema_text: str,
    expected_output_text: str,
    denylist: Denylist,
) -> list[ScreenHit]:
    """Screen one document across ID/path, PDF text, ``data_schema``, and ``expected_output``."""
    hits: list[ScreenHit] = []
    sources: tuple[tuple[str, str], ...] = (
        ("id_path", f"{doc_id} {pdf_rel_path}"),
        ("data_schema", data_schema_text),
        ("expected_output", expected_output_text),
        ("pdf_text", "\n".join(page_texts)),
    )
    for source_name, blob in sources:
        conf, pii = screen_text_blob(blob, denylist)
        for category in sorted(conf):
            hits.append(ScreenHit(doc_id=doc_id, source=source_name, category=category))
        for category in sorted(pii):
            hits.append(ScreenHit(doc_id=doc_id, source=source_name, category=f"pii:{category}"))
    return hits


def select_candidates(
    candidates: Sequence[CandidateDocument],
    denylist: Denylist,
) -> SelectionResult:
    """Apply the deterministic qualification funnel to ``candidates``."""
    strict_bd = [c for c in candidates if is_strict_born_digital(c.tags, c.page_texts)]
    arr_bearing = [c for c in strict_bd if has_array_of_objects(c.data_schema)]
    post_conf: list[CandidateDocument] = []
    clean: list[CandidateDocument] = []
    for cand in arr_bearing:
        hits = screen_document(
            doc_id=cand.doc_id,
            pdf_rel_path=cand.pdf_rel_path,
            page_texts=cand.page_texts or (),
            data_schema_text=cand.data_schema_text,
            expected_output_text=cand.expected_output_text,
            denylist=denylist,
        )
        conf_hits = [h for h in hits if not h.category.startswith("pii:")]
        if not conf_hits:
            post_conf.append(cand)
            if not hits:
                clean.append(cand)
    ids = tuple(sorted(c.doc_id for c in clean))
    return SelectionResult(
        total=len(candidates),
        strict_born_digital=len(strict_bd),
        array_bearing=len(arr_bearing),
        post_confidentiality=len(post_conf),
        qualifying_ids=ids,
        manifest_sha256=manifest_sha256(ids),
    )


def select_from_extractbench_dir(source_dir: Path, root: Path | None = None) -> SelectionResult:
    """Run the full selection funnel over a local ExtractBench checkout (370 docs).

    Expects ``{short,medium,long}.jsonl`` and ``pdfs/<pdf_rel_path>`` inside
    ``source_dir``, and requires the ``external`` extra (``pypdf==7.2.0``).
    """
    from doc_extract_eval.ingestion.pdf import extract_pdf_pages

    denylist = load_external_denylist(root)
    candidates: list[CandidateDocument] = []
    for split in ("short", "medium", "long"):
        jsonl_path = source_dir / f"{split}.jsonl"
        with jsonl_path.open(encoding="utf-8") as handle:
            for line in handle:
                row = json.loads(line)
                pdf_rel = str(row["pdf"])
                pdf_path = source_dir / "pdfs" / pdf_rel
                if not pdf_path.is_file():
                    pdf_path = source_dir / pdf_rel
                page_texts: Sequence[str] | None
                try:
                    page_texts, _ = extract_pdf_pages(pdf_path.read_bytes())
                except Exception:
                    page_texts = None
                schema_text = str(row.get("data_schema") or "{}")
                candidates.append(
                    CandidateDocument(
                        doc_id=str(row["id"]),
                        pdf_rel_path=pdf_rel,
                        tags=tuple(row.get("tags") or ()),
                        data_schema=json.loads(schema_text),
                        data_schema_text=schema_text,
                        expected_output_text=str(row.get("expected_output") or "{}"),
                        page_texts=page_texts,
                    )
                )
    return select_candidates(candidates, denylist)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evals.external.select",
        description="Verify or reproduce the pinned ExtractBench q60_strict_clean manifest.",
    )
    parser.add_argument("--root", type=Path, default=Path(), help="repository root")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="manifest path (default: evals/external/q60_strict_clean.json)",
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=None,
        help="optional local ExtractBench directory to re-run the full 370-doc funnel",
    )
    args = parser.parse_args(argv)
    if args.source_dir is not None:
        result = select_from_extractbench_dir(args.source_dir, root=args.root)
        print(
            f"select: funnel {result.total} -> {result.strict_born_digital} born-digital -> "
            f"{result.array_bearing} array -> {result.post_confidentiality} post-conf -> "
            f"{len(result.qualifying_ids)} strict-clean"
        )
        print(f"select: manifest_sha256 {result.manifest_sha256}")
        if result.manifest_sha256 != PINNED_MANIFEST_SHA256:
            print(
                f"select: mismatch! expected {PINNED_MANIFEST_SHA256}",
                file=sys.stderr,
            )
            return 1
        return 0
    manifest_path = args.manifest or (args.root / DEFAULT_MANIFEST)
    manifest = load_manifest(manifest_path, verify_pinned=True)
    print(
        f"select: verified {manifest.manifest_id} ({manifest.n_documents} docs) "
        f"manifest_sha256={manifest.manifest_sha256}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
