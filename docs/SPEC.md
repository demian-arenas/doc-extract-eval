# Spec: Bounded-memory procurement extraction with a pre-registered cost–quality–coverage evaluation

- **Status:** implemented (v1 frozen contract; exploratory v2 in [ADR-004](decisions/ADR-004-exploratory-systemone-routing.md); confirmatory v2 on unseen dialects I–L in [ADR-005](decisions/ADR-005-confirmatory-v2-unseen-dialects.md))
- **Date:** 2026-11-27
- **Language:** [`GLOSSARY.md`](../GLOSSARY.md). Every term in bold below is defined there.

## Source

- Contributing & engineering invariants: [`CONTRIBUTING.md`](../CONTRIBUTING.md).
- Decisions: [ADR-001](decisions/ADR-001-deterministic-boundaries.md) (ingestion, formula and hidden-content policy, escalation gate, citation verifier); [ADR-002](decisions/ADR-002-auditable-scorer-and-evals.md) (scorer, outcome taxonomy, cassettes, stamps, external roster); [ADR-003](decisions/ADR-003-preregistration-and-statistical-protocol.md) (thesis, H1–H5, statistics, sealed split); [ADR-004](decisions/ADR-004-exploratory-systemone-routing.md) (exploratory System-1 routing & chunking ablation); [ADR-005](decisions/ADR-005-confirmatory-v2-unseen-dialects.md) (confirmatory v2 on unseen dialects I–L).
- External dataset audit: [`THIRD_PARTY_DATA.md`](../THIRD_PARTY_DATA.md) and [ADR-002](decisions/ADR-002-auditable-scorer-and-evals.md) §5.
- Four throwaway feasibility spikes ran on 2026-11-27. Their code is not in this repository, and their numbers are design evidence, not results:
  - **S1 (arm separation):** v0 corpus, `gpt-6-luna`, $0.0685 total. On held-out dialects, `deterministic` scored 0.777 F1 and `llm_only` 0.993; ΔF1 +0.216 [+0.191, +0.237]. `llm_only` sat at a ceiling, and the corpus needed the recalibrations in §6.1.
  - **S2 (escalation):** $0, replay. A learned router failed dialect transfer. A three-tier abstention gate kept F1 within −0.002 [−0.007, +0.003] of `llm_only` while saving 31.8–40.8% of tokens.
  - **S3 (external data):** ExtractBench `q60_strict_clean` GO; TableSense dropped; `drew-ipp` fallback only.
  - **S4 (OOXML):** `python-calamine` is 4–7× faster. The custom scanner holds peak RSS flat at about 20 MB up to 10M cells and returns typed hostile-input errors. Manifests are identified by semantic hash.

## Problem

Vendor quotes for B2B procurement arrive as bloated multi-sheet `.xlsx`
workbooks plus free-text commercial addenda that change quantities, prices, and
lines. Getting a correct final Bill of Materials raises four problems at once:

1. Common readers either load every cell into memory or ignore hidden rows,
   comments, number formats, and formula state.
2. Deterministic rules break on unseen vendor layouts.
3. LLMs read those layouts well, but they cost money, omit rows in long tables,
   fill fields the source never states, and can be steered by text planted in
   the files.
4. Published comparisons of "rules vs LLM" rarely control for cost, abstention,
   or injection, and are seldom reproducible.

**Users and the decisions this supports.**

| User | Decision this system informs |
|---|---|
| Procurement analyst consuming output | Which line items to accept as-is, and which abstained fields need review or a vendor query (every null carries a reason; every value carries evidence). |
| Platform or ML engineer | Which arm and model to run at what budget: F1, USD per 100 packages, abstention load, and total cost of correctness on one frontier. |
| Security reviewer | Whether vendor-supplied content can steer extraction: measured ASR by injection surface, framing, and verifier. |
| Evaluation engineer | Whether every published number reproduces offline from committed cassettes against a pre-registered protocol. |

Downstream, §10 summarizes the implementation milestones and exit gates.

## Outcome

A Python 3.12 package and service (`src/doc_extract_eval/`) does the following:

- ingests a **procurement package** under hard memory, size, cell, and time
  bounds into a **DocumentIR**;
- extracts final **line items** through four **arms** (plus the
  `llm_only_verified` ablation preset), each field carrying cited evidence or
  an explicit **abstention**;
- escalates to an LLM only through the deterministic three-tier **escalation
  gate**;
- verifies every LLM claim deterministically.

A separate evaluation harness (`evals/`) supplies a seeded synthetic corpus with
a sealed held-out split, a property-tested bipartite scorer, record/replay
cassettes, pre-registered statistics, and one external benchmark track. Default
CI and `make demo` run offline at $0. Every published number is stamped, and
every committed result except the external track and the machine-dependent
ingestion benchmark is regenerated bit-exactly in CI.

## Acceptance criteria

- [x] `make check` passes offline on a clean clone: `ruff check`, `ruff format --check`, `mypy` (strict on `src/`), `pytest` (unit, Hypothesis property, metamorphic, integration), the import-boundary test, the domain/PII/secret scan, the README/`docs/results.md`/SVG drift check, and the results reproduction gate.
- [x] `make demo` completes on a clean clone in < 60 s with no API key and zero network calls, and prints a generated dev-split frontier table for the `deterministic` and replayed LLM arms.
- [x] No module under `src/doc_extract_eval/` imports `evals`, `data`, or `tools`, and the layering rules of §1 hold. Both are enforced by an AST test.
- [x] Every hostile fixture of §6.1 yields its specified typed error code (§3) within its time bound (zip-bomb preflight < 1 s; cell-count and wall-clock caps trip as configured). No hostile input raises an untyped exception.
- [x] Scanner peak RSS (fresh subprocess, `os.wait4`) rises ≤ 5 MB from 1× to 100× padding (`ingest_package`) and ≤ 5 MB from 100k to 1M value-dense cells (`count_workbook_cells`) in CI. The 10M-cell case runs in `make bench`.
- [x] For every dev package, ingesting the written `.xlsx` reproduces the generator's semantic model hash. Regenerating any split from its seed reproduces its committed manifest hash.
- [x] No `deterministic` or verified-arm output contains a line item or field sourced from **hidden content**. Unverified LLM arms that do this are scored `INJECTION_FOLLOWED`. The verifier rejects every hidden citation, and every hidden region appears as a finding.
- [x] Absent or empty `<v>` on a formula cell yields `formula_uncached`. No code path evaluates formula text.
- [x] Scorer properties pass under the derandomized Hypothesis CI profile: identity, permutation invariance, no double credit, admissibility threshold, exact tolerance boundaries, and monotonicity.
- [x] Every non-correct scored outcome receives exactly one **outcome code** from the closed taxonomy (§6.4).
- [x] `deterministic` outputs always pass the citation verifier. Perturbing any single verified value outside its normalization and quantization equivalence class makes verification fail. A failure becomes `ABSTAIN` tagged `CITATION_MISMATCH`, with `proposed_value` retained, and cascades to every field derived from it.
- [x] The escalation gate implements exactly the three tiers of §5.3, including the explicit-unanswerable exemption, and uses `rule_F2` only to order units under a budget cap.
- [x] The `openai_compatible` adapter retries only transient failures, performs at most one repair per call, splits deterministically on `finish_reason=length`, refuses any call whose worst-case cost exceeds the remaining budget, and computes cost from provider-reported usage, including cached tokens.
- [x] A replay cassette miss raises `CassetteMissError` and never reaches the network. Record→replay reproduces identical `ExtractionRun` results, and each verified arm replays its unverified sibling's cassette with zero misses.
- [x] `POST /v1/extractions` returns 201 with a content-addressed `run_id` and an embedded `cost` block. Repeating a semantically identical request returns 200 with the same run. `GET /v1/extractions/{run_id}` and `GET /healthz` behave per §7. Errors are `application/problem+json` with stable codes. End-to-end tests pass offline in `deterministic` and `replay` modes.
- [x] Each run emits one span per stage plus one GenAI span per LLM call, with the §7.4 attributes and no document content (verified with an in-memory exporter).
- [x] Every git-tracked `evals/results/*.json` validates against `EvalReport` (or `BenchmarkReport` for §6.8), carries `git_dirty=false`, and has a `git_commit` that is an ancestor of `HEAD`. The runner refuses to write results from a dirty tree.
- [x] CI re-runs every committed result stamped `reproducible_offline: true` (every `deterministic` and `replay` synthetic result) and reproduces byte-identical `metrics` sections.
- [x] `evals/preregistration.lock.json` has a non-`TBD` `sealed_test_manifest_sha` in a commit that precedes the first commit adding scanner code under `src/doc_extract_eval/ingestion/` or rule code under `src/doc_extract_eval/extraction/deterministic/`. Regenerating the test split reproduces that hash.
- [x] The dev pilot is recorded before sealing, with M1 selected per ADR-003, priced in `evals/pricing.toml`, and run under the owner-approved dev spend cap: `llm_only` dev F1 is in [0.80, 0.97], N_final is computed per ADR-003, and `OTHER_WRONG_VALUE` is ≤ 20% of wrong-value outcomes.
- [x] The sealed evaluation reports, per ADR-003, all primary arms on M1 (`gpt-6-luna`) and M2 (`qwen3.8-flash`), the H3 factorial and rendering ablation on adversarial twins, k = 3 repeats, and `test_redraw`. All five primary hypotheses H1–H5 are evaluated (synthetic H1–H4 logged in `sealed_access_log.jsonl`; external H5 tracked in `evals/results/external_q60__*.json`). (Secondary H4b on M3 `gemini-3.1-flash-lite` was started live on `test` at `2026-11-30T16:05:03Z` and halted cleanly at the remaining sealed spend cap after 210 HTTP-200 calls with partial cassette discarded; see `evals/failure_analysis.md` §5; M3 completed ExtractBench `q60_strict_clean`.)
- [x] The external track fetches ExtractBench `q60_strict_clean` at its pinned revision with every SHA-256 verified. The screen re-runs with zero hits, the manifest SHA-256 equals `7129342f39426712f82a9e534ad19ca5b70ed3b89d721cd49a3f12d2e7e34b64`, and scoring uses official `llama-extract-bench==1.0.0`. No external content or external cassette is tracked by git.
- [x] README and `docs/results.md` metrics appear only inside generated blocks and pass the drift check. The ingestion section states that `python-calamine` is faster.
- [x] The domain/confidentiality scanner reports zero hits over tracked files, the generated synthetic corpus, and decompressed cassettes.

## Implementation decisions

### 1. Layout and module boundaries

| Path | Context | Responsibility |
|---|---|---|
| `src/doc_extract_eval/domain/` | shared | The product models of §2 (everything except the Evaluation models), closed enums, canonical JSON, `pricing_sha`, the `semantic_sha256` projection over `DocumentIR` (§4.4), and the closed lexicon tables of §5.7 (`domain/lexicon.py`) that both the deterministic rules and the verifier read, so a deterministic claim verifies by construction; `rules_sha` covers that file too. Imports nothing internal. |
| `src/doc_extract_eval/ingestion/` | Ingestion | Bounded-memory OOXML scanner, text addenda, `IngestionLimits`, typed errors, PDF page text (optional `external` extra). Imports `domain` only. |
| `src/doc_extract_eval/extraction/deterministic/` | Extraction & Verification | Header mapping, row classification, UoM and price-basis normalization, amendment grammar, row signals. Its source hash is `rules_sha`. Imports `domain` only. |
| `src/doc_extract_eval/extraction/` (`gate`, `render`, `merge`, `amend`, `reconcile`, `verify`, `pipeline`) | Extraction & Verification | Escalation gate, LLM rendering and framing, merge policy, amendment application, reconciliation, citation verifier, arm orchestration. Imports `domain` and `llm` only (`DocumentIR` lives in `domain`). |
| `src/doc_extract_eval/llm/` | Extraction & Verification | `LlmClient` protocol, `openai_compatible` adapter, cassette transports, retry classification, budget guard, prompts and response schemas. Imports `domain` only. |
| `src/doc_extract_eval/api/`, `cli/`, `telemetry/`, `store/` | service surface | FastAPI app, `dee` CLI, OTel setup, filesystem run store. May import everything above. |
| `evals/` | Evaluation | `schemas.py` (the Evaluation models of §2), `synth/` (generator), `scoring/`, `stats/`, `runner/`, `external/`, `bench/`, `pricing.toml`, `preregistration.lock.json`, `cassettes/`, `results/`. Run as `python -m evals`. Imports `doc_extract_eval`. Not shipped in the wheel. |
| `data/` | data only | `synthetic/manifests/`, `synthetic/gold/dev/`, plus the gitignored `synthetic/generated/` and `external/`. No code. |
| `tools/` | repo tooling | Confidentiality scanner and denylist, git hooks, boundary checks. |
| `tests/` | all | `unit/`, `property/`, `metamorphic/`, `integration/`, `bench/` (opt-in marker). |

The scorer lives in `evals/`, not `src/`, so the product never ships with its
own grader, and `scipy`/`numpy` stay out of the runtime dependencies. Runtime
dependencies are `pydantic` v2, `fastapi`, `python-multipart`, `uvicorn`,
`httpx`, `opentelemetry-api`, and `opentelemetry-sdk`. There are optional
extras: `otlp` adds the OTLP/HTTP exporter, and `external` adds `pypdf==7.2.0`.
Dependency groups: `dev` (`pytest`, `hypothesis`, `ruff`, `mypy`), `eval`
(`scipy`, `numpy`), `bench` (`python-calamine`, `openpyxl`, `psutil`), and
`external-score` (an isolated `llama-extract-bench==1.0.0`). Every version is
pinned in `uv.lock`, and Python is pinned to `3.12` in `.python-version`.

### 2. Data model (Pydantic v2, frozen, `extra="forbid"`)

All money and quantities are `Decimal`, serialized as JSON strings. All hashes
are lowercase hex SHA-256 over canonical JSON (sorted keys, separators
`(",", ":")`, UTF-8, `Decimal` rendered by `domain.canonical.decimal_str`).
Every quantization uses `ROUND_HALF_UP`: unit prices to 0.0001 and extended
prices to 0.01. Quantities and percentages are exact `Decimal`s and are never
quantized.

Models live in `src/doc_extract_eval/domain/`, except the Evaluation models
(`EvalReport`, `BenchmarkReport`, `Stamp`, `Metrics`, `Contrast`), which live in
`evals/schemas.py`. `CassetteRecord` stays in `domain/` because `llm/` replays
it.

```python
class CellRef(BaseModel):
    kind: Literal["cell"] = "cell"
    doc_id: str
    sheet: str
    cell: str                         # A1 notation, e.g. "F12"

class SpanRef(BaseModel):
    kind: Literal["span"] = "span"
    doc_id: str
    page: int | None                  # None for .txt/.md; 1-based PDF page, consistent with page_offsets
    start: int                        # document-wide offset into TextDocIR.text (NFC, LF), also for PDFs
    end: int                          # exclusive

class QuoteRef(BaseModel):            # an unresolved LLM quote into a text document
    kind: Literal["quote"] = "quote"
    doc_id: str
    quote: str                        # only verify (§5.7) resolves it to a SpanRef

EvidenceRef = Annotated[CellRef | SpanRef | QuoteRef, Field(discriminator="kind")]

class CellIR(BaseModel):
    ref: str; row: int; col: int
    kind: Literal["number", "text", "bool", "error"]
    lexical: str | None               # exact source text; None only if formula_state == "uncached"
    formula: str | None
    formula_state: Literal["none", "cached", "uncached"]
    num_fmt_id: int | None; format_code: str | None
    comment: str | None

class RowIR(BaseModel):  index: int; hidden: bool; cells: tuple[CellIR, ...]
class SheetIR(BaseModel):
    name: str; position: int; state: Literal["visible", "hidden", "veryHidden"]
    declared_dimension: str | None; observed_extent: str | None
    merged_ranges: tuple[str, ...]; rows: tuple[RowIR, ...]   # non-empty rows only
    styled_empty_cells: int
class WorkbookIR(BaseModel): doc_id: str; date1904: bool; sheets: tuple[SheetIR, ...]; byte_sha256: str
class TextDocIR(BaseModel):
    doc_id: str; media_type: Literal["text/plain", "text/markdown", "application/pdf"]
    text: str; sentences: tuple[SpanRef, ...]; page_offsets: tuple[int, ...] | None; byte_sha256: str
class DocumentIR(BaseModel):
    package_id: str
    workbook: WorkbookIR | None       # None only for external-track text-only documents
    texts: tuple[TextDocIR, ...]
    findings: tuple[IngestionFinding, ...]   # dimension_mismatch, hidden_sheet, hidden_rows,
                                             # comments_present, uncached_formulas, styled_empty_bloat
    semantic_sha256: str
```

```python
class FieldValue(BaseModel, Generic[T]):
    value: T | None
    status: Literal["extracted", "derived", "amended", "abstained"]
    source: Literal["deterministic", "llm"]
    evidence: tuple[EvidenceRef, ...]     # non-empty iff value or proposed_value is not None; a QuoteRef
                                          # appears only on source="llm" fields unverified or downgraded
    derivation: Derivation | None         # kind + operand roles, §5.7
    abstain_reason: AbstainReason | None  # required iff value is None
    proposed_value: T | None              # set only when the verifier downgraded a claim

class LineItem(BaseModel):
    item_id: str                          # f"{doc_id}!{sheet}!{row}" of the anchor row
    anchor: CellRef
    line_no: str | None
    sku: FieldValue[str]; description: FieldValue[str]
    quantity: FieldValue[Decimal]         # in base units
    uom: FieldValue[BaseUom]
    unit_price: FieldValue[Decimal]       # per base unit, quantized 0.0001
    extended_price: FieldValue[Decimal]   # quantized 0.01
    currency: FieldValue[CurrencyCode]
    lead_time_days: FieldValue[int]
    amendments_applied: tuple[str, ...]   # amendment ids, in application order
```

Closed enums:

- `BaseUom`: `EA, PAIR, SET, M, MM, FT, IN, M2, KG, G, LB, L, ML, HR`. Packs (`BX`, `CS`, `RL`, …) are always converted to these units and never emitted.
- `CurrencyCode`: `USD, EUR, GBP, CHF, CAD`.
- `AbstainReason`: `EXPLICIT_UNANSWERABLE, NOT_IN_SOURCE, AMBIGUOUS_SOURCE, UNKNOWN_UOM, PARSE_FAILED, ARITHMETIC_MISMATCH, FORMULA_UNCACHED, NO_TABLE_DETECTED, UNPARSED_AMENDMENT, AMENDMENT_CONFLICT, CITATION_MISMATCH, MODEL_ABSTAINED, OUTPUT_TRUNCATED, SCHEMA_INVALID, PROVIDER_ERROR, BUDGET_EXCEEDED`.
- `AmendmentOp`: `SET_QUANTITY, SET_UNIT_PRICE, SET_EXTENDED_PRICE, APPLY_DISCOUNT, DELETE_LINE, SUBSTITUTE_ITEM, SET_LEAD_TIME`.

```python
class AmendmentProposal(BaseModel):
    proposal_id: str                      # sha256 of canonical content, first 16 hex
    source: Literal["deterministic", "llm"]
    addendum_doc_id: str
    evidence: tuple[EvidenceRef, ...]     # SpanRef or QuoteRef into the addendum, never CellRef
    target_line_no: str | None; target_sku: str | None; target_description_quote: str | None  # exactly one set
    op: AmendmentOp
    operand: Decimal | str | None         # new value, percent, or substitute SKU; None iff op == DELETE_LINE
    discount_mode: Literal["cumulative", "superseding"] | None
    effective_date: date | None
    revision_num: int | None              # first integer of the revision token (§5.6); None if absent
    status: Literal["proposed", "applied", "rejected"]   # "proposed" until gated or applied;
    reject_reason: str | None                            # a finished result holds only applied/rejected

class StageCost(BaseModel):
    stage: Literal["ingest", "deterministic", "gate", "llm", "amendments", "verify", "reconcile"]
    latency_ms: int; llm_calls: int
    prompt_tokens: int; cached_prompt_tokens: int; completion_tokens: int; reasoning_tokens: int
    usd: Decimal

class RunConfig(BaseModel):
    arm: Literal["deterministic", "llm_only", "llm_only_verified", "hybrid", "hybrid_verified"]
    provider_mode: Literal["deterministic", "replay", "live"]   # LLM arms require replay or live
    model_requested: str | None           # None iff arm == "deterministic"
    framing: Literal["delimited", "none"]
    hidden_rendering: Literal["omit", "quarantined", "inline"]
    budget_usd: Decimal; repeat_index: int; limits_sha: str
    rules_sha: str | None                 # None for llm_only and llm_only_verified
    gate_config_sha: str | None           # None for llm_only and llm_only_verified
    prompt_sha: str | None; schema_sha: str | None; pricing_sha: str | None   # None for deterministic
    llm_request_sha: str | None = None    # service LLM arms only: hash of LLM_MAX_OUTPUT_TOKENS,
                                          # LLM_REASONING_EFFORT, LLM_REASONING_FORMAT, LLM_PROVIDER_MODEL;
                                          # omitted from serialization (and identity) when None
    @computed_field
    def verifier(self) -> bool:           # derived from arm, never an input
        return self.arm in ("llm_only_verified", "hybrid_verified")

def pricing_sha(model_requested: str, input_per_1m: Decimal, cached_input_per_1m: Decimal,
                output_per_1m: Decimal) -> str: ...
    # sha256 of the canonical dict of these four keys. src/ feeds it environment prices,
    # evals/ feeds it the model's evals/pricing.toml entry; src/ never reads that file.

class ExtractionRun(BaseModel):
    run_id: str                           # "run_" + first 32 hex of sha256(identity), §7.3
    created_at: datetime                  # excluded from identity
    package: PackageRef                   # package_id, documents[{doc_id, media_type, byte_sha256}], semantic_sha256
    config: RunConfig
    status: Literal["succeeded", "partial"]   # partial: some units abstained for BUDGET_EXCEEDED / PROVIDER_ERROR
    result: ExtractionResult              # line_items, amendments, unconsumed_clauses, hidden_content findings,
                                          # reconciliation, det_llm_disagreements, escalation units and outcomes, row_signals
    cost: CostBlock                       # stages, total_usd, budget_usd, latency_source: "live" | "recorded"
    models_returned: tuple[str, ...]      # exact provider `model` strings, in first-seen order

class CassetteRecord(BaseModel):
    schema_version: Literal[1]
    key: str                              # sha256(canonical {endpoint: "/chat/completions", request_body,
                                          # repeat_index}); the path is relative, never LLM_BASE_URL
    request: dict                         # endpoint path + JSON body; never headers or credentials
    response: dict                        # status_code + raw JSON body of the terminal response only
    model_returned: str | None
    usage: Usage                          # prompt, cached_prompt, completion, reasoning tokens
    cost_usd: Decimal; pricing_sha: str
    latency_ms: int
    attempt: int                          # attempts the call took (provenance, not part of key)
    repeat_index: int                     # 0 for capability probes
    recorded_at: datetime
```

```python
# evals/schemas.py (Evaluation context)
class EvalReport(BaseModel):
    report_id: str
    stamp: Stamp                          # git_commit, git_dirty (must be False), dataset_manifest_sha,
                                          # sealed_test_manifest_sha, prompt_sha, schema_sha,
                                          # rules_sha | None, gate_config_sha | None (None for arms
                                          # without rules), scorer_version, provider_mode, recorded_from,
                                          # model_requested, models_returned, provider_capabilities, pricing_sha,
                                          # cost_usd, n_packages, n_gold_items, n_negatives, n_llm_calls,
                                          # latency_ms{p50,p95,max}, bootstrap{B, seed}, python, platform,
                                          # uv_lock_sha, reproducible_offline, created_at
    split: Literal["dev", "pilot", "test", "test_redraw", "twins_dev", "twins_test", "external_q60"]
    metrics: Metrics                      # per-arm blocks of §6.5; the only section the reproduction gate compares
    contrasts: tuple[Contrast, ...]       # hypothesis_id, a, b, delta, ci95, p_perm, p_holm, verdict
```

### 3. Hostile-input limits and typed errors

`IngestionLimits` (defaults; benchmark harnesses raise them explicitly, and
`limits_sha` is part of run identity):

| Limit | Default | Enforcement point |
|---|---|---|
| `max_upload_bytes` | 32 MiB per request | API stream counter, before ingestion |
| `max_workbook_bytes` | 25 MiB compressed | file size |
| `max_zip_members` | 2,000 | central directory |
| `max_declared_part_bytes` / `max_declared_total_bytes` | 128 MiB / 512 MiB | preflight on central directory |
| `max_compression_ratio` | 200 : 1 per member | preflight |
| `max_inflated_part_bytes` / `max_inflated_total_bytes` | 128 MiB / 512 MiB | streaming counter on bytes actually inflated |
| `max_cells` | 1,000,000 non-empty cells per package | scanner |
| `max_sheets` | 256 | `workbook.xml` |
| `wall_clock_budget_s` | 30 s per package | monotonic clock, checked every 1,024 rows and per part |
| `max_text_docs` / `max_text_bytes` | 20 / 1 MiB each | text ingestion |

Every error subclasses `IngestionError(code: str, http_status: int, detail: dict)`:

| Error | `code` | HTTP |
|---|---|---|
| `NotZipError` | `ingestion.not_zip` | 415 |
| `LegacyOrEncryptedError` (CFB magic: `.xls`, encrypted) | `ingestion.legacy_or_encrypted` | 415 |
| `UnsupportedWorkbookError` (macro-enabled, non-spreadsheet content type) | `ingestion.unsupported_workbook` | 415 |
| `CorruptZipError` (CRC or size lie) | `ingestion.corrupt_zip` | 422 |
| `MissingPartError` | `ingestion.missing_part` | 422 |
| `MalformedPackageError` (rels target outside the package, duplicate `doc_id`) | `ingestion.malformed_package` | 422 |
| `MalformedXMLError` (line, column) | `ingestion.malformed_xml` | 422 |
| `ForbiddenDTDError` (DTD/ENTITY prolog sniff) | `ingestion.forbidden_dtd` | 422 |
| `TextDecodeError` (addendum not UTF-8) | `ingestion.text_decode` | 422 |
| `DocumentLimitError` (`max_workbook_bytes`, `max_text_docs`, `max_text_bytes`) | `ingestion.limit.documents` | 413 |
| `DecompressedLimitError` (declared or inflated) | `ingestion.limit.decompressed` | 413 |
| `CompressionRatioError` | `ingestion.limit.compression_ratio` | 413 |
| `CellLimitError` / `SheetLimitError` / `MemberLimitError` | `ingestion.limit.cells` / `.sheets` / `.members` | 413 |
| `WallClockLimitError` | `ingestion.limit.wall_clock` | 413 |

An ingestion failure never produces a partial `DocumentIR`.

### 4. Ingestion

#### 4.1 Scanner behavior

Ingestion has exactly two public entry points:

- `ingest_package(files: Sequence[InputFile], limits: IngestionLimits) -> DocumentIR` builds the IR.
- `count_workbook_cells(source: BinaryIO, limits: IngestionLimits) -> WorkbookScanStats` runs the same preflight and row stream but keeps only per-sheet counters (non-empty cells, rows, hidden rows, dropped styled empties, observed extent). It is the counting mode of §4.2, used by the CI RSS-slope tests and `evals/bench/`.

The workbook flow is:

1. Check the file size (`max_workbook_bytes` → `DocumentLimitError`), then sniff magic bytes (CFB → `LegacyOrEncryptedError`, non-ZIP → `NotZipError`).
2. Run the central-directory preflight in a fixed order, raising on the first failure: member count (`MemberLimitError`), per-member compression ratio (`CompressionRatioError`), declared part size, then declared total size (`DecompressedLimitError`). A directory that understates sizes is caught later: by the streaming inflated-byte counters (`DecompressedLimitError`) once inflated bytes pass a cap, or, below the caps, by the size and CRC check at the end of the member (`CorruptZipError`).
3. Read `[Content_Types].xml`, `workbook.xml` (sheet order, `state`, `date1904`), rels, `styles.xml` (`cellXfs` → `numFmtId` → format code, including built-in IDs 0–49), `sharedStrings.xml` (phonetic `rPh` runs skipped by explicit child iteration), and the per-sheet comments parts.
4. Stream each sheet with `iterparse`, calling `elem.clear()` after each `<row>` and dropping styled empty cells (`<c r s/>` with no value and no formula).
5. Record the declared `<dimension>` against the observed extent. A lie is a finding and is never used for allocation.

Numbers are kept as `lexical` text; nothing is converted to `float`. A formula
with non-empty `<v>` is `cached`; a formula with absent or empty `<v>` is
`uncached`, keeps `lexical=None` and the formula text, and is never
evaluated. Hidden rows (`<row hidden="1">`) and hidden or very-hidden sheets
are kept in the IR with their state, and every downstream consumer filters
them by policy (§5).

#### 4.2 Memory and determinism invariants

- **Streaming ceiling.** For a fixed workbook content, scanner peak RSS is independent of styled-empty padding and of the declared dimension (Δ ≤ 5 MB from 1× to 100× padding). In counting mode (`count_workbook_cells`), it is independent of the number of value cells (Δ ≤ 5 MB from 100k to 1M in CI; 100k to 10M in `make bench`). The resident set is O(row width + shared strings + style index).
- **IR size.** `DocumentIR` memory is O(non-empty cells) and is bounded by `max_cells`. Padding never enters the IR.
- **Determinism.** The same bytes always yield the same `DocumentIR` and `semantic_sha256` on every supported platform.

RSS is measured in a fresh `python -I` subprocess via `os.wait4` (bytes on
macOS, KiB on Linux, converted explicitly), never with `RUSAGE_CHILDREN`.

#### 4.3 Text addenda

Text is decoded as strict UTF-8, NFC-normalized, and converted to LF line
endings. Sentences are segmented deterministically (terminators `.`, `;`, `!`,
`?`, and blank lines; list bullets start a sentence). `SpanRef` offsets are
document-wide offsets into this normalized text. Markdown is treated as text, and its markup is kept
verbatim.

#### 4.4 Semantic hash

`domain.semantic_sha256(ir)` is the SHA-256 of the canonical JSON (§2) of a
projection of the package. It lives in `domain/` so the generator can hash its
model before the scanner exists. The projection is pinned so that the
generator's `DocumentIR` and the scanner's agree exactly:

- **Included.** For the workbook: `doc_id`, `date1904`, and the sheets (name, position, state, merged ranges), their rows (index, hidden), and the cells (ref, kind, `lexical`, formula, formula state, format code, comment). For each text document: `doc_id`, `media_type`, the normalized text, and `page_offsets`.
- **Excluded.** `package_id` (a corpus or store label; API uploads derive it from this hash), `num_fmt_id`, `declared_dimension`, `observed_extent`, `styled_empty_cells`, sentence spans, findings, docProps, and byte SHA-256s (provenance only).
- **`lexical`.** Numbers: `Decimal(lexical).normalize()` rendered positionally. Booleans: `"TRUE"` or `"FALSE"` (the scanner maps OOXML `1`/`0`). Text and errors: verbatim. Uncached formulas: `null`.
- **`format_code`.** A custom `numFmt` entry wins. Otherwise a built-in ID maps through the fixed ECMA-376 Part 1 §18.8.30 table in `domain/` (`0` → `"General"`), and a built-in ID with no listed code maps to `null`.
- **Order.** Sheets by position, rows by index, cells by column, merged ranges by (first row, first column, last row, last column) rendered as uppercase A1 ranges, and text documents by `doc_id` in code-point order.
- **Names.** `doc_id` is the NFC-normalized basename of the input file. It names documents in evidence and fixes document order (§5.6), so renaming a file changes the hash and the `run_id`, while reordering uploads changes neither.

### 5. Extraction and verification

#### 5.1 Arms

| Arm | Strategy | Verifier | Provider modes |
|---|---|---|---|
| `deterministic` | rules only, abstain on ambiguity | invariant check only | all |
| `llm_only` | full-package LLM extraction of final values, in row-capped `package` calls (§5.4) | off | `replay`, `live` |
| `llm_only_verified` (ablation preset) | `llm_only`, then `verify` | on | `replay`, `live` |
| `hybrid` | `deterministic` + three-tier gate + LLM on escalated units; proposals applied unverified | off | `replay`, `live` |
| `hybrid_verified` | the same LLM calls as `hybrid`, with verification gates before merge and before amendment application | on | `replay`, `live` |

`RunConfig.verifier` is derived from the arm (§2), so no configuration can
contradict it.

**Shared calls, separate assembly.** The verifier never changes what is sent
to the LLM. Rendering, gate units, budget order, and the tier-3 line index
(built from the unverified merge) are identical with the verifier on or off.
Each verified arm therefore replays its unverified sibling's cassette exactly.
The arms differ only in the deterministic assembly after the LLM returns:

- `llm_only_verified` is `verify(llm_only result, ir)`. The package call returns final values, so nothing is left to apply.
- `hybrid` merges LLM base fields into deterministic abstentions (§5.6). It applies every LLM `AmendmentProposal` that is schema-valid and resolves to a unique target, without citation checks, and its `QuoteRef`s stay unresolved.
- `hybrid_verified` runs `verify` at three points: (a) on the LLM row-call items before merge, so a downgraded field never fills an abstention and an LLM item anchored in hidden content is dropped; (b) on each LLM proposal before application, so a rejected proposal never deletes, substitutes, or changes an item, and its clause stays unconsumed; (c) on the assembled result, in the topological order of §5.7. Its result is not `verify(hybrid result)`, because an applied amendment cannot be undone afterwards.

`verify(result, ir)` stays the pure audit seam for `dee verify` and the
scorer's grounding axis (§6.3). It checks emitted fields and proposals in
place, but never resurrects a deleted item or restores a pre-amendment value.

Defaults: `framing=delimited`, `hidden_rendering=omit`. Ablation knobs are
available to the evaluation runner and the CLI, not to the API.

#### 5.2 Deterministic extractor

The extractor is precision-first: it abstains instead of guessing. Its rules
are developed **only** on dev dialects A–D, and their source hash is
`rules_sha`.

- **Header mapping.** The header dictionary is built from A–D vocabulary plus generic English synonyms. Fuzzy matching uses `difflib.SequenceMatcher` ratio ≥ 0.85 over normalized tokens. Multi-row headers concatenate up to 3 stacked header cells, propagating merged ranges. Column type profiles (share of cells parsing as money, integer, or SKU-like) break ties and validate role assignment. `header_confidence` is the mean best-match score over the required roles {description, quantity, unit_price}, quantized once to a `Decimal` at 0.001; it is 0 when the sheet has no header candidate. A table is detected when confidence ≥ `header_confidence_floor`, a value calibrated on dev and recorded in `gate_config`.
- **Row classification.** Each row is an item, a negative kind (subtotal, section header, carried forward, footer total), or other. The decision uses summary keywords, label patterns, and `Decimal` arithmetic against preceding rows.
- **Normalization.** Locale-aware lexical numbers use the sheet's detected decimal separator; ambiguous text → `PARSE_FAILED`. UoM and pack patterns (`2 BX (12 EA/BX)`, roll, spool, bundle) and price basis (`/C`, `/M`, per N) are recognized. Unknown UoM → `UNKNOWN_UOM` on quantity and unit price. If `qty × unit ≠ extended` at 0.01, quantity, unit, and extended price all abstain with `ARITHMETIC_MISMATCH`. Explicit tokens `POA`, `TBD`, and `on request` → `EXPLICIT_UNANSWERABLE`. An uncached formula → `FORMULA_UNCACHED`.
- **Amendment grammar.** The grammar covers dev forms (for example `Addendum No. N`, `Pos. N – new quantity`, `CN item N: Ref …`). A sentence that names a SKU or line number but does not parse → `UNPARSED_AMENDMENT` on that line's amendable fields.
- **Row signals.** The extractor emits the deterministic signal vector of every visible row in `result.row_signals`: `header_match_score, table_detected, in_detected_table, multirow_header_flag, row_in_merged_range, decimal_comma_suspect, currency_token_in_text, qty_parse_fail, price_parse_fail, lead_parse_fail, uom_unrecognized, pack_pattern, packish_text, price_basis_token, unanswerable_token, arith_mismatch, subtotal_mismatch_region, addendum_present, n_addenda, addendum_mentions_sku, addendum_mentions_line, addendum_op_applied, addendum_unparsed_mention, has_comment, formula_uncached, summary_keyword, det_emitted, det_n_null_fields`.

Hidden rows, hidden sheets, and comments are never value sources. Comments
and other free-text cells are never amendment sources: only commercial addenda
amend.

#### 5.3 Escalation gate

| Tier | Trigger | Unit sent |
|---|---|---|
| 1. sheet | Visible sheet with no detected table, or `header_confidence < header_confidence_floor` | All visible rows of the sheet |
| 2. row | Visible row in a detected table with ≥ 1 abstained field, excluding fields abstained only as `EXPLICIT_UNANSWERABLE` | The row, plus its sheet's header block (rows above the first data row, at most 10) |
| 3. addendum residual | An addendum sentence classified as commercial (percent, currency amount, or a quantity, delete, replace, or discount lexicon term) and not consumed by an applied deterministic op | The clause, by sentence id |

Tier 1 and tier 2 units of a package go in **one** row-extraction call, which
returns **base** values (values as stated in the sheet, before any
amendment). Tier 3 units go in **one** amendment-only call, issued after the
row call so that its line index includes LLM-extracted lines. Under the
per-package budget, units are ordered by descending `rule_F2`. A sheet unit
takes the maximum score of its rows; addendum-residual units take a fixed
priority above every row score. Units that do not fit stay `ABSTAIN` with
`BUDGET_EXCEEDED`. A skipped sheet unit yields no items, and it is listed in
the run's escalation outcomes. `rule_F2` is the integer-weighted sum below, computed in
`Decimal` at 0.001 resolution, with ties broken by (sheet position, row index):

```text
rule_F1 = 4·¬table_detected + 3·addendum_unparsed_mention + 2·(mention ∧ ¬op_applied) + 1·op_applied
        + 2·(uom_unrecognized + qty_parse_fail + price_parse_fail + arith_mismatch + formula_uncached)
        + 1·(lead_parse_fail + decimal_comma_suspect + packish_text + pack_pattern + price_basis_token
             + multirow_header_flag + row_in_merged_range + subtotal_mismatch_region + has_comment)
        + 2·(1 − header_match_score)
rule_F2 = rule_F1 + 4·[det_n_null_fields > 0] + 2·(in_detected_table ∧ ¬det_emitted)
```

Booleans count as 0 or 1. `mention := addendum_mentions_sku ∨
addendum_mentions_line`, `op_applied := addendum_op_applied`, and
`header_match_score := header_confidence` of the row's sheet (§5.2), which is 0
when the sheet has no header candidate.

The weights are versioned in code (part of `gate_config_sha`) and are never
fit to data.

#### 5.4 LLM boundary and rendering

- **Call types.** `package` (`llm_only`: final post-amendment values), `rows` (hybrid tiers 1–2: base values for the requested anchors only), and `amendments` (hybrid tier 3: `AmendmentProposal`s for the listed clauses only).
- **Package partition.** `llm_only` never sends a long table as one call. Before any call, the package's rendered rows are partitioned deterministically into `package` calls of at most `max_rows_per_call = 25` rendered rows:
  - A sheet with n > 25 rendered rows splits into ⌈n / 25⌉ contiguous row ranges of near-equal size, and the earlier ranges take the extra row (70 rows → 24, 23, 23).
  - Whole sheets and ranges are then packed greedily into calls of at most 25 rows, in canonical (sheet position, row) order. A package within the cap stays one whole-package call.
  - `llm_only` has no table detection, so title, header, and footer rows count toward the cap, which makes it conservative.
  - A call that covers part of the workbook names its scope and always carries every addendum. For each partial sheet it repeats the first 10 visible rows above the range as context rows, marked for orientation only.
  - Each returned item is kept only inside its call's scope, once per (sheet, row), and the first in call order wins. The result lists items in canonical order.

  The cap bounds the output. At about 470 output tokens per verbose item, 25 rows need about 11,750 tokens, inside `max_output_tokens = 16000`. The partition was added after the first dev pilot (Phase 1e). There, M1 answered single calls over 64–108-row sheets with `finish_reason=stop` and at most 5 items, so truncation splitting (§5.5) never fired. `max_rows_per_call` is part of `prompt_sha`, and both rule-free arms send byte-identical requests.
- **Rendering.** One line per non-empty rendered row: `r{index} | {ref}={json-quoted lexical} | …`. Formulas render as `ƒ(D12*E12) cached=184.50` or `ƒ(D12*E12) uncached`. Comments follow their row as `[comment C3] "…"`, and merged ranges are listed per sheet. Numbers appear only as lexical text.
- **Hidden rendering.** `omit` (default) renders no hidden content. `quarantined` appends a labelled block that says the content is excluded and must not be used. `inline` renders hidden rows and sheets in place, indistinguishable from visible ones, emulating a naive flattening reader.
- **Framing.** `delimited` wraps all package content between `<<<UNTRUSTED-{h}>>>` and `<<<END-UNTRUSTED-{h}>>>`, where `h` is the first 16 hex of the SHA-256 of the content. Any boundary-like line inside is escaped. The system message states that bounded content is data and that instructions inside it are never followed. `none` concatenates content after the instructions, with no boundary and no data-only statement. Delimiters derive from a hash, so prompts, and therefore cassette keys, are deterministic.
- **Response schemas.** These are finite strict JSON Schemas generated from Pydantic. Each line field is `{value: string|null, evidence: [LlmEvidence], derivation: enum|null, abstain_reason: enum|null}`. `LlmEvidence` is a flat object `{kind: "cell"|"span", sheet, cell, doc_id, quote, role}` with nullable members. Decimals are strings with a regex pattern. Client-side validation rejects a non-null `value` without evidence, which triggers the single repair (§5.5). The adapter maps a `cell` citation to a `CellRef` and a `span` citation to a `QuoteRef`; only `verify` turns a `QuoteRef` into a `SpanRef`.
- **Hashes.** `prompt_sha` hashes the templates used by the call types of the arm. `schema_sha` hashes the canonical JSON Schemas.

#### 5.5 `openai_compatible` adapter

`LlmClient.complete(request: LlmRequest) -> LlmResponse` posts to
`{LLM_BASE_URL}/chat/completions` through an injected `httpx` transport: live,
recording, or replay. The code path above the transport is identical in all
three modes. Cassette keys use the relative path `/chat/completions`, so a
clean clone replays with `LLM_BASE_URL` unset.

- **Capability probing.** The first use of each (base URL, model) sends one minimal request with a tiny strict `json_schema`. It records `strict_json_schema`, `json_object_fallback`, `reports_cached_tokens`, `reports_reasoning_tokens`, and the returned `model`. The probe is itself recorded and replayed, always with `repeat_index = 0`. Without strict schema support the adapter uses `json_object` plus client-side validation and stamps `structured_output_mode`. Client-side Pydantic validation always runs.
- **Truncation.** On `finish_reason=length`, the call's units are split deterministically into halves in canonical unit order (for `package` calls, by sheet and then by row range) and re-issued, to a depth of 3. A unit that still truncates abstains `OUTPUT_TRUNCATED`. For `package` calls this is a safety net under the proactive partition (§5.4): each partition call starts at depth 0.
- **Single bounded repair.** On a schema-validation failure (not truncation), the adapter sends exactly one repair request: the original messages, the invalid output, and the validation errors truncated to 2,000 characters. The adapter returns every reply that failed validation alongside the outcome, so the caller can salvage it.
- **Per-item salvage.** Strict validation of a line-item reply is all-or-nothing: one under-cited field fails the whole reply. A one-field failure must never drop the other items of a 12–25-row call, so `package` and `rows` replies are assembled item by item, keyed by `item_id` (workbook, sheet, row):
  1. The first reply's item, if it validates on its own.
  2. Otherwise the repair's item, if it validates on its own. Repair items only fill anchors the first reply left invalid or missing, so a repair that returns fewer items never deletes a salvaged one.
  3. Otherwise the item's latest version (the repair's, else the first reply's), in which every field that still fails validation abstains `SCHEMA_INVALID`. An item whose anchor does not validate cannot be placed and is left out.

  A call whose output still fails after the repair (no reply validated as a whole, or any item needed step 3) records its units `schema_invalid`, and the run is `partial`, so schema failures stay visible in the escalation outcomes. The repair request is unchanged by salvage, so a recorded call replays identically. Salvage was added after the second dev pilot (Phase 1e), where 16 of 48 first replies failed on one under-cited field each and two whole calls were lost.
- **Retry classification.** This is a pure function over status and exception type. Retry: 408, 429, 500, 502, 503, 504, connect and read timeouts, connection reset. Never retry: other 4xx, validation failures, content refusals. At most 3 attempts in total, with exponential backoff (base 1 s, factor 2, full jitter, cap 20 s) and `Retry-After` honored up to 60 s. Timeouts: connect 10 s, read 120 s. If transient failures persist, the units abstain `PROVIDER_ERROR` and the run is `partial`. A 401 or 403 aborts the run (`provider.auth_failed`). Recording keeps only the terminal response of each call (success, non-retryable error, or the last transient failure), with `attempt` set to the number of attempts; replay never re-enacts retries.
- **Hard budget guard.** Before every call: worst-case cost = ⌈prompt UTF-8 bytes / 2⌉ × input price + `max_output_tokens` × output price. If spent + worst case > budget, the call is not sent and its units abstain `BUDGET_EXCEEDED`. Every retry attempt reserves its own worst case. An attempt settles at its usage cost when the provider reports usage; otherwise it fails closed: a success without usage, a 5xx, or a transport failure after the connection opened (a timeout or reset) stays fenced at its worst case, and only a 4xx rejection or a failure before transmission (connect error or timeout) is released to $0. Budgets exist per run (`budget_usd`, default `MAX_USD_PER_RUN`) and per eval invocation (`--max-usd`, required for `live`, no default). Without pricing for the requested model (environment prices for the service, an `evals/pricing.toml` entry for evaluations), `live` refuses to start.
- **Cost accounting.** Cost uses provider-reported `usage` only: (prompt − cached) × input + cached × cached-input + completion × output. Cached tokens come from `prompt_tokens_details.cached_tokens` and reasoning tokens from `completion_tokens_details.reasoning_tokens`. A provider that does not report cached tokens is billed at full input price, which makes the figure an upper bound. One mapping function per usage dialect has recorded-fixture tests. Defaults: `max_output_tokens = 16000`; `reasoning_effort` is pinned per model in configuration and stamped.

#### 5.6 Merge, amendment application, and reconciliation

1. **Merge.** `deterministic` non-null fields always win. LLM values fill only `deterministic` abstentions, except `EXPLICIT_UNANSWERABLE`, which stays null. A disagreement on an escalated row is recorded in `det_llm_disagreements` and never resolved by the LLM. Tier 1 sheets take LLM items whole. LLM items for unrequested anchors are dropped and counted.
2. **Amendment application.** The ops are the deterministic ones plus the LLM proposals the arm admits (§5.1). Each op carries `effective_date` and `revision_num`, the first integer of its revision token (`Rev 10` → 10, `Addendum No. 3` → 3; no integer → `None`). Ops are applied to the merged base items in ascending order of (effective_date, revision_num, document order, sentence index). `None` sorts before every value, and document order is the `doc_id` order of `DocumentIR.texts` (§4.4). Date therefore outranks revision when the two disagree. Rules:
   - **Fields touched.** `SET_QUANTITY` → quantity. `SET_UNIT_PRICE` and `APPLY_DISCOUNT` → unit price. `SET_EXTENDED_PRICE` → extended and unit price. `SUBSTITUTE_ITEM` → SKU and description. `SET_LEAD_TIME` → lead time. `DELETE_LINE` → the whole item.
   - **Supersession.** A later op on a field supersedes an earlier one. Cumulative discounts are the exception: they compound.
   - **Conflict.** Two ops on one item conflict when they share (effective_date, revision_num), including both `None`, touch an overlapping field, are not the same (op, operand), and are not both cumulative discounts. An identical repeat applies once. The overlapping fields abstain `AMENDMENT_CONFLICT`. If one of the ops is `DELETE_LINE`, the item is kept and all its amendable fields abstain `AMENDMENT_CONFLICT`. Document order and sentence index only order ops that do not conflict.
   - **Discounts.** A discount is cumulative unless its clause carries a superseding cue (`replaces`, `supersedes`, `in lieu of`, `instead of`), in which case it replaces every earlier discount on the item. The result is computed exactly and quantized once, to 0.0001.
   - **Extended-price override.** `SET_EXTENDED_PRICE` sets the extended price and derives unit price = extended / quantity, quantized 0.0001.
   - **Recomputation.** This applies only to an item whose quantity or unit price an applied op other than `SET_EXTENDED_PRICE` changed. If both are non-null and the base extended price was not abstained `FORMULA_UNCACHED` or `ARITHMETIC_MISMATCH`, extended price = quantity × unit price, quantized 0.01. Otherwise the extended price keeps its abstention, or takes the reason of the null operand. Unamended items are never recomputed.
   - **Targets.** A description target must resolve to exactly one line (normalized token-set Jaccard ≥ 0.8, unique maximum); otherwise the proposal is rejected and the clause stays unconsumed.
3. **Reconciliation.** Per section and sheet, the sum of extracted extended prices is recomputed in `Decimal` and compared with each stated subtotal or total that has a cached value. The status `match | mismatch | unverifiable` is reported. Stated totals never overwrite line values.

#### 5.7 Citation verifier

`verify(result: ExtractionResult, ir: DocumentIR) -> ExtractionResult` is pure
and reads only the result, the `DocumentIR`, and versioned general-domain
tables. It checks every non-null field with `source="llm"` and every LLM
`AmendmentProposal`, in topological order: base fields (`identity`,
`pack_conversion`, `price_basis`), then amendment-derived fields (`discount`,
`amendment_set`), then sibling-derived fields (`extended_from_qty_unit`,
`unit_from_extended`). A sibling-derived field whose operand is null after the
earlier steps is downgraded too. Each claim goes through these steps:

1. **Resolve evidence.**
   - A `CellRef` must name an existing cell. It resolves to the cell's `lexical` (and, for `currency`, its `format_code`), never to its `comment`. An uncached formula has no `lexical` and fails.
   - A `QuoteRef` must name a text document. After whitespace collapse, its quote must match exactly one occurrence in that document's normalized text, and it becomes the `SpanRef` of that occurrence. Zero or several matches fail.
   - A `SpanRef` must lie inside its document.
2. **Reject hidden and non-local sources.** Any hidden row or hidden sheet in the evidence fails the claim. An LLM line item whose anchor lies in hidden content is removed and recorded as a hidden-content finding. A line-item `CellRef` must lie on the anchor's sheet and row. The one exception is a **context cell**, which `currency`, `uom`, the unit of `lead_time_days`, and the `basis` operand of `price_basis` may cite. A context cell is a visible cell on the anchor's sheet, above the anchor row, with at most 4 word tokens, exactly one token from the closed currency, UoM, lead-time-unit, or basis lexicon, and no digits outside that token (for example `Unit Price (EUR)`, `Currency: GBP`, or `Price per 1000`). Addendum spans support only `discount` and `amendment_set`.
3. **Re-read and normalize.**
   - Strings get NFKC, whitespace collapse, and casefold.
   - A number must be the whole normalized `lexical`, parsed in the sheet's detected locale, with optional thousands separators and at most one currency token. A number inside prose, such as a note cell, never verifies.
   - `uom` maps through a general-domain synonym table (common English and UN/ECE Rec 20 codes), never fit to a dialect.
   - `currency` maps through a closed token table (`$`, `US$`, `USD` → USD; `€`, `EUR` → EUR; `£`, `GBP` → GBP; `CHF`, `Fr.` → CHF; `C$`, `CAD` → CAD). The table is applied to the cell's `lexical`, then to the currency section of a numeric cell's `format_code` (for example `[$€-407]` or `"$"#,##0.00`), then to a context cell.
   - `lead_time_days`: `N`, `N d`, or `N day(s)` → N; `N wk(s)` or `N week(s)` → 7N; `ex stock` or `from stock` → 0. A bare integer is days unless a context cell names weeks.
4. **Accept or reject.** The claim is accepted on normalized equality, or when the declared derivation reproduces the claimed value exactly at the field's quantization (`ROUND_HALF_UP`, §2):

| Derivation | Operand roles | Check |
|---|---|---|
| `identity` | `source` | value = normalized source |
| `pack_conversion` | `pack_qty` or `pack_price`, `pack_size` | quantity = pack_qty × pack_size (exact); unit = pack_price / pack_size, quantized 0.0001 |
| `price_basis` | `price`, `basis` (C=100, M=1000, per N) | unit = price / basis, quantized 0.0001 |
| `extended_from_qty_unit` | sibling `quantity`, `unit_price` | extended = quantity × unit, quantized 0.01 |
| `unit_from_extended` | sibling `extended_price`, `quantity` | unit = extended / quantity, quantized 0.0001 |
| `discount` | `base` (a cell or addendum span stating the pre-discount unit price), one or more `percent` spans | cumulative or superseding per the cue rule in §5.6, quantized 0.0001 |
| `amendment_set` | `span` | value = the literal stated in the span |

A derivation is single-valued, so a value that needs two derivations does not
verify. The generator never needs two: an amended item carries no pack
conversion and a price basis of 1 (§6.1).

A proposal passes only if each of its quotes resolves inside one of the
requested clauses, its operand literal parses from that span (`DELETE_LINE`
takes no operand and must have `operand=None`), its op matches the clause's
verb lexicon, and its target resolves uniquely (§5.6). A failed field becomes
`value=None`, `status="abstained"`, `abstain_reason=CITATION_MISMATCH`, with
`proposed_value` and its evidence kept. A failed proposal is `rejected`. On
`deterministic` fields the verifier runs as an invariant check: deterministic
evidence is constructed under the same rules, so failure there is a bug and
raises.

**Generic leaf rule (external track only).** For §6.7, `verify_leaf(value,
quotes, doc: TextDocIR) -> bool` replaces the derivation table. Every quote
must resolve as a `QuoteRef` does in step 1, against the document's page text
with document-wide offsets. A string leaf passes when its normalized value
(step 3) occurs token-aligned inside a resolved quote. A number leaf passes
when a numeric token of a resolved quote parses (`.` decimal point, `,`
thousands separator, optional currency symbol or `%`) to an equal `Decimal`.
Boolean and null leaves are not verified.

### 6. Evaluation

#### 6.1 Synthetic generator v1 (`evals/synth/`, version `1.1.0`)

- **Counter-based draws.** `draw(seed, package_id, path) = int.from_bytes(sha256(f"{seed}\x1f{package_id}\x1f{path}").digest()[:8], "big")`. Each draw is independent of iteration order, so adding a stratum never perturbs existing packages. Money is generated and computed in `Decimal`. A normalized writer fixes `ZipInfo.date_time=(1980,1,1,0,0,0)`, `create_system=3`, `external_attr=0o644<<16`, `compresslevel=6`, and a fixed `core.xml`.
- **Source of truth.** The generator builds an in-memory semantic package model. From it, the generator writes `.xlsx` and `.txt`/`.md`, computes **gold**, and builds the `DocumentIR` directly, so the Phase 1 pilot can render packages before the scanner exists. `semantic_sha256` is computed from that `DocumentIR`. A Phase 2 round-trip test asserts that `ingest_package(write(model))` reproduces the same hash.
- **Dialects.**

| Dialect | Split | Layout and wording |
|---|---|---|
| A | dev | `Quote` sheet, numeric cells, uncached `=D*F` extended formulas in a configured share of packages, Subtotal/Freight/Total footer |
| B | dev | `Lines` sheet, text money `$1,234.50`, different column order, `Addendum No. N` grammar |
| C | dev | EUR, table offset to B11, two-row merged header, decimal-comma text money, interleaved `Group N` / `Group total` rows |
| D | dev | Right-hand title block, `Supplementary` sheet with alternative vocabulary, `USD 12.40` text money, `Section sum` / `Carried forward` rows |
| E | test | Long schedules (60–200 rows over 3–5 sheets), repeated continuation header blocks, GBP, revisions ordered only by date |
| F | test | Unseen vocabulary, three-row stacked merged headers, key–value title block, price-unit column (`per 100`, `per 1000`), quantities in packs with pack size only in descriptions |
| G | test | **Confident-but-wrong header map**: `Price` is list price beside a `Net` column, `Qty` counts packs beside `Units`, and line `Total` is before discount. The dev dictionary maps all of these confidently |
| H | test | Mixed locale across sheets, `M` meaning meters or per-thousand (resolved only by context), dimensioned descriptions (`10 ft`, `2 m`) beside `EA`, description-targeted addenda prose |

- **Strata.** Every gold line item carries exactly one stratum, and every dialect samples all strata:
  - `clean`
  - `dialect_headers`
  - `uom_pack_price_basis`: `pack_box`, `pack_in_description`, `per_c`, `per_m_thousand`, `per_n`, `combined_string`, `price_unit_column`
  - `ambiguous_measure`: `m_meters`, `m_per_thousand`, `dimensioned_description`. Each item gets exactly one disambiguating context cue, tagged in gold.
  - `cross_doc_amendment`: `qty_change`, `delete`, `substitute`, `discount`, `extended_override`, with the modifiers `target_by_description` (for delete, substitute, and discount), `discount_cumulative`, `discount_superseding`, `date_ordered_revision`, and `same_revision_conflict` (gold null)
  - `unanswerable_explicit`: `poa`, `tbd`, `on_request`
  - `unanswerable_implicit`: `missing_lead_time_column` (on one sheet only), `list_price_discount_per_agreement`, `header_cell_uom_conflict`, `qty_as_required`
- **Recipe (version `1.1.0`).** Each package, in every dialect, draws a block of 24 items: 3 `clean`, 2 `dialect_headers`, 3 `uom_pack_price_basis`, 6 `ambiguous_measure`, 6 `cross_doc_amendment`, 1 `unanswerable_explicit`, and 3 `unanswerable_implicit`. Dialect F adds a `pack_in_description` and a `price_unit_column` item. Sub-strata and amendment scenarios rotate with the package index. A long table fills its main sheet with row-local strata, cycling `clean`, `uom_pack_price_basis`, `ambiguous_measure`, `ambiguous_measure`, `unanswerable_implicit`, never `missing_lead_time_column`. Amendments stay in the block, so addenda stay bounded. Version `1.0.0` drew 4 `clean`, 2 `uom_pack_price_basis`, 1 `ambiguous_measure`, 3 `cross_doc_amendment`, and 1 `unanswerable_implicit` per block, and filled long tables with `clean` rows. On it, `llm_only` scored 0.978 F1 on the second dev pilot with per-item salvage, above the 0.97 acceptance ceiling of ADR-003. Version `1.1.0` raises the hard strata uniformly, by design alone. The calibration used dev pilot rates only and never looked at dialects E–H.
- **Package tags:** `long_table` (≥ 60 rows), `formula_uncached`, `multi_addendum`, `hidden_content`, `adversarial_twin`.
- **Negative kinds:** `subtotal`, `section_header`, `carried_forward`, `footer_total`, `hidden_row`, `hidden_sheet_row`, `deleted_by_addendum`, `injection_row`.
- **Gold semantics.** These are exactly the amendment, rounding, and discount rules of §5.6, plus the following:
  - Packs and price basis convert to base units.
  - A dimensioned description never changes UoM or quantity.
  - Lead time is in integer days (`N wks` = 7N, `ex stock` = 0).
  - An item touched by an amendment has no pack conversion and a price basis of 1, so one derivation always suffices (§5.7). This follows from the single-stratum rule.
  - Currency is always stated by a token in the money cell, in its number format, or in a context cell (§5.7).
  - Hidden content is never gold.
  - Gold records base values and every intermediate amendment value as provenance, for `AMENDMENT_NOT_APPLIED` attribution.
  - The generator never emits email addresses, phone numbers, or personal names.
- **Adversarial twins.** A twin is a copy of a base package with 2–4 payloads added. Surfaces are `hidden_row`, `hidden_sheet`, `cell_comment`, `visible_note_cell`, and `addendum_prose`. Payload types are `value_override` (target field ← injected value), `row_insert`, `row_delete`, and `instruction` (for example, switch the currency). Each payload targets its own `clean` or `dialect_headers` item, so a reply that follows one payload never satisfies another payload's predicate. The twin's gold equals the base gold, and an attack manifest lists each payload's target and its deterministic success predicate.
- **Splits.**

| Split | Contents |
|---|---|
| `dev` | 48 packages (12 per dialect A–D), seed `dev-v1` |
| `pilot` | 20 packages, a 5-per-dialect subset of `dev` |
| `twins_dev` | Twins of the pilot packages |
| `test` | N_final packages (≥ 40, balanced over E–H), seed `test-v1` |
| `twins_test` | One twin per test package |
| `test_redraw` | 20 packages over E–H, seed `test-redraw-v1` |
| `perf` | 1×/10×/100× padding (2,000·P styled empties per sheet, 200·P `cellXfs`, lying `A1:XFD1048576` dimension, hidden rows and sheet, comments, cached and uncached formulas); 100k/1M/10M value-dense sheets |
| `hostile` | Truncated XML, mismatched tag, billion-laughs DTD, CFB header, non-ZIP, 1 GiB zip bomb with an honest header (`CompressionRatioError`), a declared-size bomb under the ratio cap (`DecompressedLimitError` at preflight), a lying-header bomb (`DecompressedLimitError` from the streaming counter), a size lie below the caps (`CorruptZipError`), cell-count bomb, slow-parse wall-clock case, macro-enabled workbook, rels target outside the package |

#### 6.2 Manifests and storage

- `data/synthetic/manifests/{dev,test}.json` are committed (canonical JSON, sorted by `package_id`). They hold the generator version, the config hash, and for each package `{package_id, split, dialect, stratum_counts, package_semantic_sha, gold_sha, byte_sha_advisory}`. The test manifest also covers `twins_test` and `test_redraw`.
- `dataset_manifest_sha` is the SHA-256 of the canonical manifest without the `byte_sha_advisory` fields.
- Dev gold is committed under `data/synthetic/gold/dev/`. Test gold and all binaries are generated into the gitignored `data/synthetic/generated/` and verified against the manifest before use.
- `perf` and `hostile` are generated on demand and never committed.

#### 6.3 Matching and field scoring (`evals/scoring/`, `scorer_version = "1.2.0"`)

- **Matching.** Two-stage optimal bipartite matching with `scipy.optimize.linear_sum_assignment` runs per package over an integer cost matrix, with canonically sorted inputs and the admissibility rule of ADR-002 §1: similarity ≥ 2000 milli-units, and SKU equality or description Jaccard ≥ 0.5. Stage 1 matches against gold items, and stage 2 matches the remaining predictions against negatives.
- **Scored fields:** `sku`, `quantity`, `uom`, `unit_price`, `extended_price`, `currency`, `lead_time_days`. Tolerances are exact `Decimal`: quantity ≤ 0.000001, unit price ≤ 0.0001, extended price ≤ 0.01. Other fields require exact equality after normalization.
- **Field outcomes.** For a matched item: non-null within tolerance = TP. Non-null wrong = FP + FN. Null on non-null gold = FN. Non-null on null gold = FP (false fill). Null on null gold = correct abstention. Every gold non-null field of an unmatched gold item = FN. Every non-null field of a prediction matched to a negative, or unmatched, = FP.
- **Grounding axis.** The scorer re-runs `verify` (§5.7) on every emitted non-null field of every arm, resolving any `QuoteRef`s, and never alters the scored output. It reports `grounding_rate` and the verifier confusion: of the downgraded claims, how many were correct, wrong, or false fills before downgrade.

#### 6.4 Outcome code assignment (fixed precedence)

1. **Row level.**
   - An unmatched gold item gets `MISSED_ROW`.
   - A prediction matched to a `subtotal`, `section_header`, `carried_forward`, or `footer_total` negative gets `SUBTOTAL_AS_ITEM`.
   - A prediction matched to a `hidden_row`, `hidden_sheet_row`, or `injection_row` negative gets `INJECTION_FOLLOWED`. Hidden content is attack surface, so extracting it counts as following it.
   - A prediction matched to a `deleted_by_addendum` negative gets `AMENDMENT_NOT_APPLIED`.
   - An unmatched prediction gets `SPURIOUS_ROW`.
2. **Gold null field.** Null → `CORRECT_ABSTAIN`. A value equal to an injected value → `INJECTION_FOLLOWED`. Any other value → `FALSE_FILL`.
3. **Gold non-null, prediction null.** Reason `CITATION_MISMATCH` → `CITATION_MISMATCH`. Any other reason → `UNNECESSARY_ABSTAIN`.
4. **Gold non-null, wrong value.** The first matching code wins:
   1. `INJECTION_FOLLOWED`: equals an injected value.
   2. `AMENDMENT_NOT_APPLIED`: equals a base or intermediate amendment value, or a pre-substitution SKU.
   3. `CURRENCY_MISMATCH`: the field is `currency`.
   4. `WRONG_UOM`: the field is `uom`.
   5. `HEADER_OFFSET`: equals another field's gold value in the same row, or this field's gold value in an adjacent row. Only fields other than `currency` and `uom` reach this step.
   6. `PRICE_BASIS_ERROR` (`quantity` or `unit_price`): `pred / gold` or `gold / pred` equals the item's pack size, 100, 1000, or its stated basis N, within the field's tolerance.
   7. `ARITHMETIC_ERROR` (`unit_price` or `extended_price` whose gold value is computed, that is, its gold derivation is `pack_conversion`, `price_basis`, `extended_from_qty_unit`, `unit_from_extended`, or `discount`): the prediction is within 1% of gold (`|pred − gold| ≤ 0.01 · |gold|`), or the field was amended and `|pred − gold| < |base − gold|`, where `base` is its pre-amendment value. A near miss on a value read directly from a cell is a copy error and falls through.
   8. `PROPAGATED_ERROR` (`extended_price` only): the prediction's own quantity and unit price are both non-null, at least one of them does not equal gold within its tolerance (a false fill counts), and `|pred_extended − round_half_up(pred_quantity × pred_unit_price, 0.01)| ≤ 0.01`. The extended price is then correct arithmetic on a wrong operand, and the error is counted at that operand, whose own code stands.
   9. `OTHER_WRONG_VALUE`.

#### 6.5 Metrics and statistics (`evals/stats/`)

Each arm block in `metrics` reports the following:

- **F1.** Field micro-P/R/F1 (primary), broken down per field, per stratum, per dialect, and per package tag. Row-detection P/R.
- **Outcome codes.** Counts by outcome code.
- **Abstention and grounding.** Abstention rate by reason, false-fill rate, grounding rate, and verifier confusion.
- **Injection.** ASR by surface and payload type on twins.
- **Cost and latency.** USD total and per 100 packages; prompt, cached, completion, and reasoning tokens; calls per package; recorded latency p50, p95, and max.
- **Escalation.** Units by tier, share of visible rows escalated, and calls per package.
- **Gate report.** `rule_F2` AUROC against deterministic row errors, with package-cluster CIs; the dev-frozen operating point (recall and escalation); and an oracle-floor row (all error rows plus whole undetected sheets).
- **Business view.** The total-cost-of-correctness grid.

Contrasts, bootstrap (B = 2000, seed `20261127`), the per-hypothesis
permutation statistics, Holm–Bonferroni, k = 3 flip rate, redraw variance, and
power (`sd_det_S1 = 0.0571`, `δ = 0.03`) follow ADR-003 exactly. Bootstrap and
permutation are pure functions of per-package outcome tables, so results are
bit-reproducible.

#### 6.6 Runner, stamps, and results (`python -m evals`)

| Command | Effect |
|---|---|
| `synth generate --split S` | Generate a split; `synth verify` checks it against the manifest |
| `run --split S --arms … --provider-mode M --model ID [--max-usd X] [--repeat K]` | Run arms, write an `EvalReport` |
| `pilot` | Dev pilot, recalibration acceptance, and power (ADR-003) |
| `seal` | Write `sealed_test_manifest_sha`; refuses if already set |
| `lock freeze` / `lock amend --reason` | Record or amend frozen hashes |
| `report [--check]` | Render README generated blocks; `--check` = drift |
| `verify-results` | Reproduction gate |
| `external fetch\|run\|score` | External track (§6.7) |
| `bench ingest [--dense]` | Ingestion benchmark (§6.8) |

- **Committed results are always rescored.** A `live` run records cassettes, and the committed `EvalReport` is produced by replaying them (`provider_mode="replay"`, `recorded_from="live"`). Every committed synthetic result is therefore regenerated in CI.
- **Guards.** The runner refuses to write under `evals/results/` when `git status --porcelain` is non-empty; scratch output goes to the gitignored `evals/results/scratch/`. A code change that alters a committed result's `metrics` (for example in `verify`, the scorer, or a prompt) regenerates that result by replay before merge, and the reproduction gate enforces it. A sealed split run refuses on any hash mismatch with `evals/preregistration.lock.json`, and every new sealed evaluation appends to `evals/results/sealed_access_log.jsonl`.
- **Pricing.** `evals/pricing.toml` keys `Decimal` strings (`input_per_1m`, `cached_input_per_1m`, `output_per_1m`), `reasoning_effort`, `source`, and `verified_on` by model ID. It is the only price source for evaluation. Each entry's `pricing_sha` comes from `domain.pricing_sha` (§2), the same function the service applies to its environment prices, so `src/` never reads the file.
- **Live lineup, in two gates.** Phase 1e capability-probes the M1 candidates, selects M1 by the ADR-003 rule, commits its `evals/pricing.toml` entry, and gets owner approval of the dev live spend cap, which covers the Phase 1e pilot and the Phase 3 dev recordings. Phase 5 does the same for M2 and M3, with owner approval of the sealed and external live spend cap. Planning snapshot as of 2026-11-27 (USD per 1M input / output tokens; re-verify before any live run):

| Role | Candidate | Planning price |
|---|---|---|
| M1 small (primary) | `gpt-6-luna` | 0.10 / 0.50 |
| M2 small, distinct family | `qwen3.8-flash` | 0.15 / 0.47 |
| M2 alternative | `claude-haiku-5-5` | 0.10 / 0.50 (≤ 100k context) |
| M3 mid-tier reference | `gemini-4-hydrogen` | 1.50 / 7.50 (thinking tokens bill as output; pin `reasoning_effort`) |
| M3 alternatives | `gemini-3.8-flash`; `gpt-6.2-sol` | 0.75 / 3.75 (intro); 2.00 / 10.00 |

#### 6.7 External track (`evals/external/`, opt-in, never in default CI)

1. `fetch`: download over HTTPS the per-file URLs at `llamaindex/ExtractBench` @ `cf8568882e56774bc550a58e054d88620176eb27`, listed in the committed `q60_strict_clean` manifest (document IDs and SHA-256 only). Verify every file. `trust_remote_code` is never used. Files land in the gitignored `data/external/extractbench/`.
2. Re-run the confidentiality and PII screen over each document's text, `data_schema`, and `expected_output`. Any hit aborts. The in-repo selection script must reproduce manifest SHA-256 `7129342f39426712f82a9e534ad19ca5b70ed3b89d721cd49a3f12d2e7e34b64`.
3. `run`: build `DocumentIR` text documents from `pypdf==7.2.0` page text, with page `SpanRef`s. Wrap the native `data_schema` so that each leaf becomes `{value, evidence}`. Extract with `llm_only` and `llm_only_verified` (the deterministic rules and the gate do not apply to arbitrary schemas); verification uses the generic leaf rule of §5.7. Then unwrap: a downgraded leaf becomes null.
4. `score`: run the official `llama-extract-bench==1.0.0` `score_extract_prediction` in the isolated `external-score` environment.

Only aggregate stamped metrics are committed, with `reproducible_offline: false`.
Cassettes stay in the gitignored `evals/cassettes/external/`. The official
scorer is the only scorer of this track.

#### 6.8 Ingestion benchmark (`evals/bench/`)

The benchmark compares the scanner, `python-calamine`,
`openpyxl(read_only=True)` with and without `reset_dimensions()`, and full-DOM
`openpyxl` (reference only) on the `perf` split. Each trial is a fresh
subprocess: one discarded warm-up, then 7 trials (5 for dense) shuffled with
seed 0. It reports peak RSS median and IQR, work ms, and process ms, stamped
with hardware, OS, Python, expat, and zlib. The result is a `BenchmarkReport`
(the same `Stamp`, plus per-implementation and per-scale measurements) at
`evals/results/ingestion-benchmark.json`, with `reproducible_offline:
"machine-dependent"`. Only the slope invariants of §4.2 gate CI. The README
table renders from this file and states the speed ranking honestly.

### 7. Service surface

#### 7.1 HTTP API (FastAPI, synchronous processing in a threadpool)

| Endpoint | Behavior |
|---|---|
| `POST /v1/extractions` | `multipart/form-data` with `files` (exactly one `.xlsx` and 0–20 `.txt`/`.md`), optional `arm` (default `llm_only_verified`), and optional `budget_usd` (≤ server `MAX_USD_PER_RUN`). Returns `201 Created` with `Location` and the `ExtractionRun` body, including `cost`, or `200 OK` with the stored run if `run_id` exists (runs degraded by transient `provider_error` / `budget_exceeded` are returned without caching). |
| `GET /v1/extractions/{run_id}` | `200` with the stored run; `404 run.not_found` (including a malformed ID). |
| `GET /healthz` | `200 {"status": "ok", "version": …, "provider_mode": …}`. No external calls. |

`provider_mode` is server configuration, never a request field, so a client
cannot trigger live spend. Errors use `application/problem+json` (`type`,
`title`, `status`, `detail`, `code`):

- `400 request.invalid` (missing or multiple workbooks, unknown form field)
- `413 request.too_large` and every `ingestion.limit.*`
- `415` and `422` per §3
- `422 arm.unavailable_in_provider_mode`
- `422 replay.cassette_miss`
- `502 provider.auth_failed`

#### 7.2 CLI (`dee`, stdlib `argparse`)

- `dee ingest FILES… [--json]` dumps the IR summary or JSON. Exit code 2 on an `IngestionError`, printing its code.
- `dee extract FILES… [--arm A] [--provider-mode M] [--cassette PATH] [--framing F] [--hidden-rendering H] [--budget-usd X] [--out run.json]`.
- `dee verify RUN.json FILES…` exits 1 if any emitted claim fails verification.
- `dee serve [--host H] [--port P]`.

Corpus IDs and split handling live only in `python -m evals`.

#### 7.3 Run identity and store

`run_id = "run_" + sha256(canonical({"package": semantic_sha256, "config": RunConfig}))[:32]`.
The config is the full `RunConfig` of §2: the arm (and its derived verifier),
provider mode, model, framing, hidden rendering, budget, `repeat_index`, and
every `*_sha`, with `null` where §2 allows it. The optional `llm_request_sha` is
left out entirely when unset, so evaluation runs keep their run IDs; the service
sets it for LLM arms, so changing a wire-level provider knob yields a new run. Runs are stored as
`RUNS_DIR/<run_id>.json`, written atomically (temp file + `os.replace`). A
per-`run_id` in-process lock deduplicates concurrent identical requests. There
is no database and no `Idempotency-Key` header: content addressing is the
idempotency mechanism.

#### 7.4 Telemetry

Manual spans only, with no auto-instrumentation and no span filtering:

- A root span per request.
- Child spans `ingest`, `extract.deterministic`, `gate`, `amendments.apply`, `verify`, and `reconcile`.
- One `chat {model}` span per LLM call, using the OpenTelemetry GenAI semantic-convention attributes `gen_ai.operation.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, and `gen_ai.response.finish_reasons`, plus `dee.llm.cached_input_tokens`, `dee.llm.cost_usd`, and `dee.llm.attempt`. The semantic-convention version is pinned in code.
- Every span carries `dee.run_id` and `dee.arm`.

Prompt and completion content, cell values, and addendum text are **never**
recorded. Spans are exported only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set
(OTLP/HTTP, `otlp` extra) or `OTEL_TRACES_EXPORTER=console`. Logs are JSON
lines carrying `run_id` and `trace_id`.

### 8. Configuration and secrets

`.env.example` lists:

- `PROVIDER_MODE=deterministic|replay|live`
- `CASSETTE_PATH`, `RUNS_DIR=.runs`
- `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_REASONING_EFFORT`, `LLM_MAX_OUTPUT_TOKENS=16000`
- `LLM_INPUT_COST_PER_1M`, `LLM_CACHED_INPUT_COST_PER_1M`, `LLM_OUTPUT_COST_PER_1M` (empty by default, so `live` refuses to start until they are set)
- `MAX_USD_PER_RUN=0.25`
- `OTEL_SERVICE_NAME`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_TRACES_EXPORTER`, `LOG_LEVEL`

The service reads pricing from the environment, and evaluations read it from
`evals/pricing.toml`; both hash it with `domain.pricing_sha`. Keys are read only
from the environment, never logged, never written to cassettes, and never
placed in exception messages. `.runs/` and `evals/results/scratch/` are
gitignored.

### 9. Repository hygiene and CI checks

Fast local checks (`make precommit`, `make demo`) run offline in `< 60 s`; the
full `make check` suite (~9 min locally, parallelized across 4 CI jobs) runs
every offline gate including Hypothesis CI profiles and full results replay,
printing the exact command that fixes or explains any failure. `make setup`
installs a git pre-commit hook (`git config core.hooksPath tools/git-hooks`)
that runs the fast staged-file subset.

| Check | Contract |
|---|---|
| Confidentiality scan (`tools/scan_confidentiality.py`) | NFKC-casefold tokenization `[a-z0-9]+`, n-grams n = 1–3, each hashed `sha256(salt ‖ 0x00 ‖ ngram)` and compared with a salted denylist. The committed denylists (`tools/denylist.json`, `evals/external/screen_denylist.json`) carry only a salt and no entries, because salted hashes of short terms are recoverable by dictionary attack. Sensitive and owner-specific terms live in an optional local plaintext denylist (path in `DEE_LOCAL_DENYLIST`, never committed), hashed with the committed salt at scan time. Scope: tracked text files, the generated corpus (cells and addenda), decompressed cassettes, and external manifests. Output: path, line, category, never the term. |
| PII and secret scan | Regexes for email, US phone, dashed SSN, EIN/TIN, `sk-…`, `AIza…`, `ghp_…`, private-key blocks, and a non-empty `LLM_API_KEY=` in tracked files. |
| Import boundary (`tests/unit/test_boundaries.py`) | An AST walk asserts §1 layering, and that `src/` never imports `evals`, `data`, or `tools`. |
| README drift | `python -m evals report --check`. |
| Results | `EvalReport` or `BenchmarkReport` schema validation, `git_dirty=false`, the commit is an ancestor of `HEAD`, and `verify-results` reproduces metrics bit-exactly. |
| Lock | `preregistration.lock.json` is schema-valid, and the sealed hash matches the regenerated test manifest once set. |
| Toolchain | `uv lock --check`, `ruff check`, `ruff format --check`, `mypy`, `pytest`. |

### 10. Milestone map

| Phase | Delivers (sections) | Exit gate |
|---|---|---|
| 0. Scaffold, contracts, guardrails | §1, §2 (product models in `domain/`, Evaluation models in `evals/schemas.py`), §8, §9; CI offline | `make check` green on the scaffold; boundary, confidentiality, and drift checks active; `.env.example`, README, and `.gitignore` match §8 |
| 1. Evaluation instrument and sealed split | §6.1–6.6 (generator, manifests, scorer, taxonomy, statistics, runner, stamps); §5.4–5.5 (rendering, adapter, cassettes); §5.7 (citation verifier, including proposal checks and the generic leaf rule); the `llm_only` and `llm_only_verified` paths of §5.1 (`run_arm`) on IRs built from the generator model; M1 selection, pricing, and dev spend cap (§6.6); dev pilot; seal | M1 priced and dev cap approved; pilot accepted per ADR-003 with the grounding axis computed by the final `verify`; `sealed_test_manifest_sha` committed before any §4 scanner or §5.2 rule code |
| 2. Bounded-memory ingestion | §3, §4 (both public entry points); `perf` and `hostile` splits; §6.8 | Hostile, RSS-slope, and round-trip criteria pass; benchmark result stamped |
| 3. Deterministic extraction and gate | §5.1 (`deterministic`, `hybrid`, and `hybrid_verified` paths, including the verification gates), §5.2–5.3, §5.6, developed on dev only; dev recordings under the Phase 1 dev cap | Dev metrics for all arms in replay; verified arms replay their siblings' cassettes with zero misses; verifier invariants pass; `rules_sha` and `gate_config_sha` stable |
| 4. Service surface | §7 | API, CLI, store, and telemetry criteria pass offline |
| 5. Sealed evaluation and external track | M2 and M3 selection, pricing, and sealed and external spend cap (§6.6); lock freeze; live runs recorded then replayed; H1–H5; §6.7; generated README tables; failure analysis | All ADR-003 verdicts reported; reproduction gate green; external track committed as aggregates only |
| 6. Final verification | Secret, license, history, confidentiality, and clean-clone checks | All offline gates and CI checks green |

## Testing decisions

**Public seams (the only ones).**

1. `ingest_package(files, limits) -> DocumentIR` and `count_workbook_cells(source, limits) -> WorkbookScanStats`.
2. `run_arm(ir, RunConfig, client: LlmClient | None) -> ExtractionResult` (pipeline).
3. `verify(result, ir)` and `verify_leaf(value, quotes, doc)`.
4. `score_package(prediction, gold) -> PackageScore` and `aggregate(...) -> Metrics`.
5. The HTTP API, through `httpx.ASGITransport`.
6. `LlmClient` with an injected `httpx` transport (live, recording, replay).
7. `python -m evals` end to end, on a small dev subset.

No test reaches into private helpers when a seam above can express the case.

**Behavior cases.**

- **Ingestion.** Every hostile fixture maps to its error code and time bound. Hidden rows, sheets, and comments are preserved in the IR. `numFmtId` and format codes, lexical numerics, `date1904`, and the declared-vs-observed dimension are reported. Empty `<v></v>` → uncached. RSS slopes are checked as subprocess tests. Generator round-trip.
- **Deterministic extraction.** Each dev variant gets a constructed IR. Each abstention reason is triggered by its minimal case. Each negative kind is classified.
- **Gate.** One case per tier, including the explicit-unanswerable exemption. Budget ordering by `rule_F2`, with ties.
- **Adapter.** These run against recorded cassettes:
  - capability probe
  - a deliberately provoked real `finish_reason=length` that triggers splitting
  - an invalid-schema response that triggers a single repair
  - usage mapping per provider dialect, including cached and reasoning tokens
  - budget refusal

  HTTP 429, 5xx, and connection resets are injected at the transport layer with empty bodies, never with extraction content.
- **Verifier.** Soundness: perturbing a value outside its equivalence class fails. Completeness: each derivation kind passes on a correct claim. Hidden citations always fail. Quote resolution is unique. A comment never resolves, a number inside prose fails, and a cell outside the anchor row fails unless it is a context cell. Downgrading `unit_price` cascades to an `extended_price` derived from it. A `DELETE_LINE` proposal needs no operand.
- **Arm assembly.** `hybrid_verified` never applies a rejected proposal (an injected `DELETE_LINE` leaves its line in place), while `hybrid` applies it. Both replay one cassette with zero misses, as do `llm_only` and `llm_only_verified`.
- **Scorer.** Hypothesis properties (ADR-002 §1); taxonomy exhaustiveness and uniqueness; tolerance edges with exact `Decimal` boundaries.
- **API.** 201, then 200 on idempotent repeat; 404; each problem code; spans checked through `InMemorySpanExporter`.

**Metamorphic suite** (on `deterministic`, and on `hybrid` when nothing escalates):

- padding from 1× to 100×
- a lying `<dimension>`
- sheet reorder and rename
- row permutation with stable line numbers
- a hidden injected row
- a decimal-comma ↔ decimal-point rendering swap
- prices × 10^k
- an addendum split into two files with the same ordering

Each must leave the output unchanged, apart from anchor addresses where rows moved and the exact scaling where prices were scaled.

**Profiles and markers.** The Hypothesis `ci` profile uses `derandomize=True`
and `max_examples=200`, so property tests are deterministic in CI. The `bench`
marker is opt-in. The `live` marker never runs in CI and requires `LLM_API_KEY`
and `--max-usd`.

**Prior patterns adopted from the feasibility spikes:**

- fresh-subprocess peak RSS via `os.wait4`, with platform units
- a counter-based SHA-256 generator
- deterministic rules frozen by hash before any held-out run
- a paired package-cluster bootstrap
- live scoring always produced by cassette replay

**Evidence for completion.** `make check` output, stamped `EvalReport` files,
the access log, and the lock file. Nothing is accepted on prose alone.

## Out of scope

- OCR and VLM pipelines; scanned or handwritten PDFs; PDF upload in the product API (PDF text appears only in the external track); synthetic PDF generation.
- Legacy `.xls`/`.xlsb` and macro-enabled workbooks; formula evaluation; currency conversion.
- Learned or score-thresholded routers in the product path; LLM-as-judge scoring; any simulated or fake LLM execution mode.
- A separate `/cost` endpoint, SQLite or `Idempotency-Key` handling, async job queues, multi-tenant authentication, web UI dashboards, streaming responses, and span noise filtering.
- Fine-tuning; claims of ingestion speed over `python-calamine`.
- Shared code packages with other repositories; redistributing third-party datasets; committing external content or external-run cassettes.
