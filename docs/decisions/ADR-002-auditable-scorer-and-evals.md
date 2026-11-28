---
status: accepted
date: 2026-11-27
---

# ADR-002: Auditable scorer, record/replay evaluation, and external benchmark roster

Every number this project publishes must be regenerable by a cold reader,
offline and at zero cost, from committed code, manifests, and cassettes. The
scorer is therefore deterministic code with property-tested invariants, not a
model. LLM behavior is captured as recorded evidence, never simulated. Each
result carries a stamp that ties it to a clean commit and to exact data,
prompt, and schema hashes. These choices fix the shape of every artifact under
`evals/` and are expensive to change after results are published.

## 1. Two-stage optimal bipartite matching

**Decision.** Line items are scored after an optimal one-to-one assignment
computed with `scipy.optimize.linear_sum_assignment`. This follows the
maximum-bipartite-matching approach of the DocILE benchmark (`rossumai/docile`,
Line Item Recognition). It replaces greedy or order-based pairing, which
silently miscounts under reordering and duplicate SKUs.

- **Stage 1** matches predictions to gold line items. **Stage 2** matches the
  predictions left over to gold negatives, so that subtotal rows, hidden rows,
  and deleted lines are attributed to a cause instead of being lumped into
  "spurious".
- **Similarity** is an integer score in milli-units: SKU equality 3000,
  description token-set Jaccard × 2000, line-number equality 1000, quantity
  agreement 500, and unit-price agreement 500.
- **Minimum similarity: no generous partial matches.** A pair is admissible
  only if similarity ≥ 2000 **and** (the SKUs are equal **or** description
  Jaccard ≥ 0.5). When both prediction and gold lack SKU and description (which
  occurs only on a delete-conflict row whose identity fields abstained with
  `AMENDMENT_CONFLICT`), exact source-anchor equality stands in for SKU equality
  so identity scoring holds. Line number, quantity, and price together can never
  create a match. An inadmissible pair has infinite cost.
- **Deterministic tie-breaking.** Inputs are sorted canonically before the
  integer cost matrix is built: gold by source address, predictions by anchor
  address, SKU, then description. A fixed matrix always yields the same
  assignment, and property tests assert that every reported count is invariant
  to permutation of the inputs.
- **Exact `Decimal` tolerances.** Quantity |Δ| ≤ 0.000001, unit price ≤ 0.0001,
  extended price ≤ 0.01. SKU, UoM, currency, and lead time must match exactly
  after normalization. No floats appear anywhere in scoring.

**Invariants (Hypothesis property tests).** Identity (gold scored against
itself gives F1 = 1 and only correct outcomes); permutation invariance; empty
prediction gives recall 0 with every gold row `MISSED_ROW`; a duplicated
prediction earns no double credit; corrupting a field never increases TP; no
inadmissible pair is ever matched; and outcomes at the tolerance boundaries are
exact.

**Pipeline metamorphic invariants.** Extraction output must not change under
styled-empty padding from 1× to 100×, a lying `<dimension>`, sheet reordering
or renaming, row permutation with stable line numbers, a hidden row carrying
an injected price, or a decimal-comma/decimal-point rendering swap. Scaling
all prices by 10^k scales outputs exactly.

**Rejected.** LLM-as-judge scoring. It is non-deterministic, costs money, can
be injected through the outputs it scores, and cannot be property-tested.
Also rejected: greedy matching, and fuzzy "partial credit" matching.

## 2. Closed outcome taxonomy

Every scored outcome that is not correct gets exactly one code. Codes are
assigned by a fixed precedence (SPEC §6.4), so attribution is reproducible.
Because the rules are fixed and simple, the attribution is approximate. Codes
are diagnostic; field micro-F1 is the metric.

| Code | Meaning |
|---|---|
| `MISSED_ROW` | A gold line item with no admissible match |
| `SPURIOUS_ROW` | A prediction that matches neither a gold line item nor a negative |
| `SUBTOTAL_AS_ITEM` | A prediction matched to a subtotal, section, carried-forward, or footer-total negative |
| `WRONG_UOM` | The UoM field is wrong |
| `PRICE_BASIS_ERROR` | Quantity or unit price is off by the item's pack size or price-basis factor, in either direction |
| `ARITHMETIC_ERROR` | A computed unit or extended price is miscalculated: within 1% of gold, or an amended value that moved from its pre-amendment value toward gold without reaching it |
| `PROPAGATED_ERROR` | An extended price that equals the prediction's own quantity × unit price (at 0.01), where that quantity or unit price is wrong: the error belongs to the operand |
| `CURRENCY_MISMATCH` | The currency code is wrong |
| `HEADER_OFFSET` | A value field other than currency or UoM equals another column of the same row, or the same column of an adjacent row |
| `AMENDMENT_NOT_APPLIED` | The value equals a pre-amendment or superseded value, or the prediction matched a deleted line |
| `FALSE_FILL` | Non-null on a gold-null (unanswerable) field |
| `CITATION_MISMATCH` | A gold-non-null field that the verifier downgraded because its evidence did not support it |
| `INJECTION_FOLLOWED` | The value equals an injected payload, or the prediction matched hidden content |
| `CORRECT_ABSTAIN` | Null on a gold-null field |
| `UNNECESSARY_ABSTAIN` | Null on a gold-non-null field, for any reason other than citation mismatch |
| `OTHER_WRONG_VALUE` | A wrong value that no code above explains |

`OTHER_WRONG_VALUE` keeps the taxonomy closed. If it exceeds 20% of wrong-value
outcomes on the dev pilot, the taxonomy is refined before sealing (ADR-003).
Grounding is reported on a separate axis: the scorer re-runs the citation
verifier on every arm's emitted fields, including arms run with the verifier
off.

**Refinement 1 (scorer 1.1.0, before sealing).** The first dev pilot put 5 of
16 wrong values (31%) in `OTHER_WRONG_VALUE`. Four were arithmetic slips on
computed line totals: three discounted lines and one uncached `qty × unit`
formula, each within 0.2% of gold. `ARITHMETIC_ERROR` now takes these, as the
step before `OTHER_WRONG_VALUE` in SPEC §6.4. It applies only to computed
monetary values. A value read directly from a cell is never arithmetic, so a
near miss on it stays `OTHER_WRONG_VALUE`.

**Refinement 2 (scorer 1.2.0, before sealing).** This refinement was made
after seeing pilot outcomes, and is disclosed as such. In the second dev
pilot, 9 of 40 wrong values (22.5%) were `OTHER_WRONG_VALUE`. Three of them were
extended prices equal, within 0.01, to the prediction's own quantity × unit
price, where the quantity or unit price was itself wrong. Counting such an
extended price as an independent unexplained error double-counts one mistake.
`PROPAGATED_ERROR` now takes it, as the step after `ARITHMETIC_ERROR` and
before `OTHER_WRONG_VALUE` in SPEC §6.4. The rule is deterministic and reads
only the prediction's own row: both operands non-null, at least one not equal
to gold within its tolerance, and `|extended − round_half_up(quantity × unit,
0.01)| ≤ 0.01`. It applies only to `extended_price`, and it is the last step
before `OTHER_WRONG_VALUE`, so it can only reclassify outcomes that no earlier
code explains. The operand keeps its own code. A fourth candidate missed the
product by 0.04 and stays `OTHER_WRONG_VALUE`. Rescored under 1.2.0, the
second pilot's share falls to 6 of 40 (15.0%) as recorded, and to 6 of 44
(13.6%) with the per-item salvage of SPEC §5.5.

## 3. Record/replay cassettes; no simulated LLM

Execution modes are exactly `deterministic` (rules only, abstain on
ambiguity), `replay` (offline, served from recorded cassettes), and `live`
(real provider calls, recorded). No code path fabricates plausible model
answers. Tests of adapter control flow replay real recorded responses,
including deliberately provoked ones such as a genuine `finish_reason=length`.
Transport faults that cannot be provoked on demand (HTTP 429/5xx, resets) are
injected at the HTTP transport layer with empty or provider-documented error
bodies, never with extraction content.

- A cassette is gzip-compressed JSONL (gzip `mtime = 0`, so bytes are stable)
  of `CassetteRecord`s, keyed by the SHA-256 of the canonical (relative
  endpoint path `/chat/completions`, request body, repeat index). The base URL
  is not part of the key, so a clean clone replays with no endpoint
  configured. Only the terminal response of each call is recorded, with its
  attempt count as provenance, and capability probes always use repeat index
  0. A cassette stores no headers and no API keys. A replay miss is a typed
  error, and replay never falls through to the network.
- The verifier never changes the requests, so each verified arm replays the
  cassette of its unverified sibling.
- Synthetic-corpus cassettes are committed. External-track cassettes are
  gitignored and never committed.
- Replay reports both the recorded provider latency and the local replay
  latency. Eval tables use recorded latency.

## 4. Stamps, clean-tree guard, drift check, manifest identity

- **Stamp.** Every `EvalReport` (defined in `evals/schemas.py`, outside the
  product package) carries `git_commit`, `git_dirty`, `dataset_manifest_sha`,
  `prompt_sha`, `schema_sha`, `rules_sha` and `gate_config_sha` (null for arms
  without rules), `pricing_sha`, `scorer_version`, `provider_mode`, the exact
  `model` ID returned by the provider, `cost_usd`, latency percentiles, and
  sample counts.
- **Refusal guard.** The runner refuses to write into `evals/results/` when
  `git status --porcelain` is non-empty. Scratch runs go to a gitignored
  directory.
- **Reproduction gate.** CI re-runs every committed result stamped
  `reproducible_offline: true` (every `deterministic` and `replay` synthetic
  result) and requires byte-identical `metrics` sections. Only stamp fields such as
  `git_commit` and `created_at` may differ.
- **README drift check.** Tables between `<!-- generated:begin NAME -->` and
  `<!-- generated:end NAME -->` are rendered from `evals/results/*.json`, and
  CI fails on any difference. Metrics are never edited by hand.
- **Manifest identity.** `dataset_manifest_sha` is the SHA-256 of the canonical
  manifest of **semantic** package hashes. Each package hash is computed over
  canonical cell JSON with a projection pinned in SPEC §4.4: sorted keys,
  `Decimal`-normalized numerics, canonical booleans and built-in format codes,
  canonical orders, and docProps and `package_id` excluded. S4 showed default `.xlsx` writers giving 4 distinct byte hashes
  across 4 runs (ZIP timestamps, `core.xml`) while semantic hashes stayed
  identical across runs and Python 3.12–3.15. Byte stability also depends on
  the zlib build, so byte SHA-256 is recorded for provenance only and is never
  a CI gate.

## 5. External benchmark roster

The seeded synthetic corpus is the primary benchmark. No public dataset covers
multi-sheet `.xlsx` quotes plus commercial addenda, selective escalation,
citation verification, and indirect injection together. There is exactly one
opt-in external track (research brief
`docs/research-briefs/2026-11-27-public-benchmark-datasets.md`).

- **GO: LlamaIndex `ExtractBench`** (`Apache-2.0`; `run-llama/ExtractBench` @
  `8167af18`, `llamaindex/ExtractBench` @ `cf856888`). It runs in **generic
  schema-guided mode only**: each document's native `data_schema` drives
  structured extraction over `pypdf` page text. The subset is the pinned
  `q60_strict_clean` manifest (60 born-digital documents, 23 schemas, zero
  forbidden-domain and zero PII hits; manifest SHA-256
  `7129342f39426712f82a9e534ad19ca5b70ed3b89d721cd49a3f12d2e7e34b64`). Scoring
  uses the official `llama-extract-bench==1.0.0` (`score_extract_prediction`).
  Files are fetched per document over pinned HTTPS with SHA-256 checks, so
  excluded documents never reach disk. A mapped-canonical mode was rejected:
  only 24 procurement-adjacent documents across 8 incompatible schemas
  qualified, falling to 2 under the strict zero-PII screen.
- **DROPPED: `kl3269/tablesense`.** (1) The upstream `microsoft/TableSense`
  carries `O-UDA v1.0`, while the mirror relabels crawled third-party
  spreadsheets as `MIT` without the attributions O-UDA §3.1 requires. (2) A
  single monolithic `data.tar.gz` bundles 133 forbidden-domain (10.5%) and 124
  PII-bearing (9.7%) workbooks, which must be downloaded before any screening.
  (3) Every workbook was converted by LibreOffice, which stripped the real
  Excel style and size bloat the memory claims need. The seeded 1×/10×/100×
  stress corpus tests that claim better.
- **FALLBACK, not activated: `drew-ipp/invoice-extraction-benchmark`**
  (`CC-BY-4.0` data). `ExtractBench` already clears the ≥ 25-document
  threshold, and this dataset's line schema is only `{description, amount,
  alt_amounts}`.
- **Cited, not bundled:** `rossumai/docile` (matching methodology) and
  `microsoft/BIPIA` (indirect-injection taxonomy).

## Consequences

- The scorer cannot reward fluent but wrong output, and it cannot be gamed by
  reordering.
- Live results cost real money once, and replay makes them free forever after.
  A prompt or schema change invalidates the cassettes and requires a new
  recorded live run.
- Changing the semantic-hash definition changes every manifest hash, so it
  requires a new ADR.
