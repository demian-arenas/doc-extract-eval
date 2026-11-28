# Third-Party Data Notice

This repository's primary benchmark corpus is 100% synthetic and generated
deterministically from fixed seeds (`evals/synth/`). No raw third-party
documents, PDFs, third-party text, or external-track LLM cassettes are
committed to this repository.

## Opt-In External Benchmark Track

The repository includes an opt-in evaluation harness (`evals/external/`) for a
filtered subset of one public dataset:

- **Dataset:** LlamaIndex ExtractBench (`llamaindex/ExtractBench` on Hugging Face)
  - **Pinned revision:** `cf8568882e56774bc550a58e054d88620176eb27`
  - **License:** `Apache-2.0`
  - **Pinned subset:** `q60_strict_clean` (60 born-digital PDFs, 707 pages, 23 schemas)
  - **Manifest SHA-256:** `7129342f39426712f82a9e534ad19ca5b70ed3b89d721cd49a3f12d2e7e34b64`
  - **Manifest file:** [`evals/external/q60_strict_clean.json`](evals/external/q60_strict_clean.json)
    (contains pinned document IDs, per-file paths, and SHA-256 checksums only)
- **Official Scorer:** `run-llama/ExtractBench` (`llama-extract-bench==1.0.0`)
  - **Pinned commit:** `8167af18904f2d4363c5e0a927cdaa5a472cc986`
  - **License:** `Apache-2.0`

See [`evals/external/DATASET.md`](evals/external/DATASET.md) for the complete
selection funnel, screening criteria, and usage commands.

## Excluded and Unactivated Public Datasets

Documented in [`docs/research-briefs/2026-11-27-public-benchmark-datasets.md`](docs/research-briefs/2026-11-27-public-benchmark-datasets.md)
and [`docs/decisions/ADR-002-auditable-scorer-and-evals.md`](docs/decisions/ADR-002-auditable-scorer-and-evals.md):

- **`kl3269/tablesense` (dropped):** Not used due to upstream license-provenance
  defects (`microsoft/TableSense` `O-UDA v1.0` attribution/disclaimer omissions
  on third-party crawled spreadsheets), monolithic archive bundling of excluded
  content, and LibreOffice conversion stripping Excel style/size bloat.
- **`drew-ipp/invoice-extraction-benchmark` (fallback only, unactivated):**
  `CC-BY-4.0` data / `MIT` code; kept unactivated because ExtractBench clears
  the qualifying document threshold.
- **Cited methodology only (no data fetched or bundled):** `rossumai/docile`
  (bipartite line-item matching) and `microsoft/BIPIA` (indirect prompt
  injection taxonomy).

## Screening and Repository Hygiene

- External files are fetched strictly on demand via per-file HTTPS URLs at the
  pinned revision, verified by SHA-256 before writing, and stored exclusively
  under gitignored `data/external/`.
- `trust_remote_code=True` is never used.
- Every fetched document's text, `data_schema`, and `expected_output` is
  re-screened mechanically for confidentiality (salted-hash denylist plus
  optional `DEE_LOCAL_DENYLIST`) and PII (email, SSN, US phone, EIN/TIN) before
  use; any hit aborts.
- `make check` enforces `tools/check_external_hygiene.py`, which fails if any
  file under `data/external/` or `evals/cassettes/external/` is tracked by git.
