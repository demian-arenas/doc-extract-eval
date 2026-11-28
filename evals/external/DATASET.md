# ExtractBench External Track (`q60_strict_clean`)

This directory implements the single opt-in external evaluation track defined in
[`docs/SPEC.md`](../../docs/SPEC.md) (§6.7) and
[`docs/decisions/ADR-002-auditable-scorer-and-evals.md`](../../docs/decisions/ADR-002-auditable-scorer-and-evals.md) (§5).
It is never executed during default CI (`make check`), never commits third-party
document content or external LLM cassettes, and always fetches files per document
over pinned HTTPS with SHA-256 verification.

## Provenance and Pinned Revisions

| Component | Repository | Pinned Revision | License |
|---|---|---|---|
| Dataset files | `llamaindex/ExtractBench` (Hugging Face) | `cf8568882e56774bc550a58e054d88620176eb27` | `Apache-2.0` |
| Official scorer | `run-llama/ExtractBench` (`llama-extract-bench==1.0.0`) | `8167af18904f2d4363c5e0a927cdaa5a472cc986` | `Apache-2.0` |

- **Manifest file:** [`q60_strict_clean.json`](q60_strict_clean.json) (document IDs, split/domain tags, page counts, per-file paths, and SHA-256 digests only; zero document text, schemas, or ground-truth values).
- **Manifest SHA-256** (`sha256("\n".join(sorted(ids)))`):
  `7129342f39426712f82a9e534ad19ca5b70ed3b89d721cd49a3f12d2e7e34b64`
- **Reproduce / verify manifest:** `uv run python -m evals.external.select`

## Selection Funnel (`370 -> 60`)

All 370 ExtractBench documents (`252` short, `98` medium, `20` long) were
evaluated deterministically using `pypdf==7.2.0`, recursive JSON Schema
inspection, the salted-hash confidentiality screen, and the regex PII screen:

| Stage | Documents | Short | Medium | Long | Unique Schemas | Real / Synthetic |
|---|---:|---:|---:|---:|---:|---:|
| 0. Total ExtractBench corpus | 370 | 252 | 98 | 20 | 70 | 325 / 45 |
| 1a. `pypdf` usable text layer (`>= 100` non-ws chars/page, `>= 80%` pages `>= 50`) | 228 | 142 | 71 | 15 | — | — |
| 1b. Strict born-digital (`1a` + zero `perception:P1/P2/P3` tags) | 196 | 112 | 69 | 15 | — | — |
| 2. Schema contains repeating array of objects | 196 | 112 | 69 | 15 | — | — |
| 3. Post confidentiality screen (`D4`, `D8` 100% excluded) | 119 | 93 | 24 | 2 | 34 | 107 / 12 |
| 4a. Post confidentiality + zero SSN/EIN | 97 | 71 | 24 | 2 | 32 | 85 / 12 |
| 4b. **Strict clean (`q60_strict_clean`: zero confidentiality + zero email/phone/SSN/EIN)** | **60** | **43** | **15** | **2** | **23** | **48 / 12** |

`q60_strict_clean` spans 707 PDF pages across five domains (`D1` Finance: 37,
`D3` Government: 9, `D6` Healthcare: 8, `D5` Supply chain: 4, `D7` Legal: 2).

## Execution Mode and Scoring

- **Generic schema-guided mode only:** Each document's native `data_schema` is
  wrapped by [`schema_wrap.py`](schema_wrap.py) so every primitive leaf becomes
  `{value, evidence}`. Deterministic procurement rules and the escalation gate
  do not apply to arbitrary schemas.
- **Verification:** `llm_only` and `llm_only_verified` send byte-identical
  requests over a shared gitignored cassette under `evals/cassettes/external/`.
  `llm_only_verified` validates each non-null, non-boolean leaf against the
  PDF's `TextDocIR` (`page_offsets` + document-wide offsets) via `verify_leaf`
  and unwraps failed leaves to `null`.
- **Official scorer only:** [`score.py`](score.py) invokes
  `llama-extract-bench==1.0.0` (`score_extract_prediction`) inside an isolated
  `external-score` environment. Committed reports carry `split="external_q60"`
  and `reproducible_offline=false`.

## Hygiene and Usage

- `trust_remote_code` is never used.
- `external fetch` downloads only the 120 pinned files (`document.pdf` and
  `reference.test.json` for each of the 60 entries) into gitignored
  `data/external/extractbench/`, verifies every SHA-256, deletes and aborts on
  any mismatch, and re-runs the confidentiality + PII screen over PDF text,
  `data_schema`, and `expected_output`.
- Excluded documents never reach disk.
- `make check` runs `python -m tools.check_external_hygiene` and fails if any
  file under `data/external/` or `evals/cassettes/external/` is tracked by git.

```bash
# Fetch, verify SHA-256s, screen, and run the official scorer smoke check ($0 API spend)
make external

# Replay or record LLM arms (live requires MAX_USD and provider credentials in env)
make external MODEL=<model-id> PROVIDER_MODE=replay
make external MODEL=<model-id> PROVIDER_MODE=live MAX_USD=<cap>
```
