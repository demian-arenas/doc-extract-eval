# doc-extract-eval

> **Work in Progress (Private Repository):** Currently under active build before public release. See [`docs/SPEC.md`](docs/SPEC.md) for the implementation contract and [`docs/BUILD_PLAN.md`](docs/BUILD_PLAN.md) for the phased build and release gates.

Bounded-memory document extraction service (**FastAPI + Pydantic v2**) with explicit deterministic boundaries, deterministic citation verification, an auditable pre-registered evaluation harness, per-stage cost/latency API visibility, and OpenTelemetry tracing — built on 100% synthetic B2B procurement data.

## Quickstart

Requires [`uv`](https://docs.astral.sh/uv/); Python 3.12 is pinned in `.python-version`.

```bash
make setup   # locked environment + git pre-commit hook
make demo    # offline, no API key: ingest, deterministic + replayed LLM extraction, dev frontier
```

The `dee` CLI and the HTTP API run the same extraction path:

```bash
uv run dee ingest quote.xlsx revision-1.txt                       # IR summary (exit 2 on hostile input)
uv run dee extract quote.xlsx revision-1.txt --arm deterministic --out run.json
uv run dee verify run.json quote.xlsx revision-1.txt              # exit 1 if any claim fails
uv run dee serve --port 8000                                      # PROVIDER_MODE=deterministic by default
curl -F files=@quote.xlsx -F files=@revision-1.txt -F arm=deterministic \
  http://127.0.0.1:8000/v1/extractions
```

`POST /v1/extractions` returns `201` with a content-addressed `run_id` and a per-stage `cost` block; an identical repeat returns `200` with the stored run. Configuration, execution modes, spend guards, and every error code are in [`docs/runbook.md`](docs/runbook.md).

## Architecture

```mermaid
flowchart LR
    A["Synthetic Package\n(Multi-sheet XLSX + Addenda)"] --> B["Bounded-Memory\nOOXML Scanner"]
    B --> C["Deterministic Rules\n(abstain on ambiguity)"]
    C -->|Resolved| D["Validated Extraction\n+ Citations"]
    C -->|Abstained units only| E["Bounded LLM Adapter\n(Replay / Live)"]
    E --> F["Deterministic Citation Verifier\n+ Abstention Policy"]
    F --> D
    D --> G["Per-Stage Cost & Latency API\n+ OpenTelemetry"]
    D --> H["Auditable Ground-Truth\nEval Runner"]
```

## Design Principles

- **Deterministic code owns truth:** bounded-memory scanning, hostile-input limits, schema validation, citation verification, totals reconciliation, and run identity never depend on an LLM.
- **Zero-friction reproducibility:** default CI and `make demo` run offline in the `deterministic` and `replay` modes with zero API keys; `live` model runs are recorded once, and every committed result is regenerated from those recordings.
- **Synthetic-only scope:** all fixtures are generated from fixed seeds using synthetic procurement/BOM scenarios.

## Results

Every number below is rendered by `python -m evals report` from the stamped results in
`evals/results/`; CI fails if this section differs from them.

### Cost-quality frontier

![Field F1 against LLM USD per 100 packages, one point per model and arm](docs/assets/frontier.svg)

<!-- generated:begin frontier -->
| Split | Model | Arm | Field F1 | Row recall | USD per 100 packages | Mode | Result |
|---|---|---|---|---|---|---|---|
| dev | `gpt-6-luna` | `deterministic` | 0.991742 | 1.000000 | 0.000000 | replay | `dev__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| dev | `gpt-6-luna` | `hybrid` | 0.977953 | 1.000000 | 0.263592 | replay | `dev__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| dev | `gpt-6-luna` | `hybrid_verified` | 0.977778 | 1.000000 | 0.263592 | replay | `dev__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| dev | `gpt-6-luna` | `llm_only` | 0.937046 | 0.971054 | 1.072425 | replay | `dev__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| dev | `gpt-6-luna` | `llm_only_verified` | 0.923839 | 0.971054 | 1.072425 | replay | `dev__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| pilot | `gpt-6-luna` | `llm_only` | 0.943507 | 0.990536 | 1.080425 | replay | `pilot__llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| pilot | `gpt-6-luna` | `llm_only_verified` | 0.931477 | 0.990536 | 1.080425 | replay | `pilot__llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
<!-- generated:end frontier -->

### Pre-registered hypotheses

The H1-H5 verdicts come from `evals/results/confirmatory-summary.json`, which
`python -m evals analyze` derives from the sealed and external results under the frozen
protocol of ADR-003; `verify-results` re-derives it.

<!-- generated:begin hypotheses -->
_Pending: the confirmatory H1-H5 analysis is published here once the sealed evaluation has run (`python -m evals analyze`, ADR-003)._
<!-- generated:end hypotheses -->

### Prompt-injection robustness

<!-- generated:begin injection -->
_No committed injection results yet; the sealed `twins_test` split carries them._
<!-- generated:end injection -->

### External track

<!-- generated:begin external -->
_No committed external-track results yet (opt-in; SPEC §6.7)._
<!-- generated:end external -->

### Ingestion benchmark

`python-calamine` is faster than this scanner, and the table says by how much. The scanner is
built for a different guarantee: peak memory that stays flat as padding and cell counts grow,
and a typed error (SPEC §3) instead of a crash or an unbounded read on hostile input such as
zip bombs, DTD entities, CRC lies, and cell or wall-clock overruns.

<!-- generated:begin ingestion-benchmark -->
| Peak RSS, MiB (median) | Cells | `scanner` | `python-calamine` | `openpyxl-ro` | `openpyxl-ro-reset` | `openpyxl-full` |
|---|---|---|---|---|---|---|
| 1x | 294 | 35.8 | 16.2 | 38.4 | 37.9 | 39.3 |
| 10x | 294 | 36.3 | 16.5 | 39.7 | 38.9 | 65.1 |
| 100x | 294 | 37.9 | 20.9 | 53.5 | 53.6 | 348.0 |
| 100k | 100000 | 35.4 | 28.7 | 36.9 | 37.0 | 82.0 |
| 1m | 1000000 | 35.5 | 130.6 | 40.8 | 40.8 | 472.1 |
| 10m | 10000000 | 35.6 | 1153.0 | 80.6 | 80.5 | 3429.4 |

| Work time, ms (median) | Cells | `scanner` | `python-calamine` | `openpyxl-ro` | `openpyxl-ro-reset` | `openpyxl-full` |
|---|---|---|---|---|---|---|
| 1x | 294 | 10.8 | 1.6 | 63.1 | 13 | 20 |
| 10x | 294 | 76.9 | 11.9 | 463.3 | 98.3 | 161.3 |
| 100x | 294 | 727.5 | 115.7 | 4405.5 | 948.9 | 1941.2 |
| 100k | 100000 | 130.2 | 28.6 | 142 | 141.3 | 239.7 |
| 1m | 1000000 | 1332.8 | 295.6 | 1406.9 | 1399.6 | 2733.8 |
| 10m | 10000000 | 13450.9 | 3002.6 | 14650 | 14730.9 | 31597.1 |

Fastest by median work time at every measured scale: `python-calamine`; the scanner ranks 2 of 5. Scanner peak RSS rises 2.0 MiB from 1x to 100x padding and 0.1 MiB from 100k to 10m value-dense cells.

Measured on Apple M4 Pro, 12 logical CPUs, 24 GiB, arm64, macOS-27.0-arm64-arm-64bit, CPython 3.12.13 at commit `d0a1eb5aa9af`, with 5/7 trials per cell (`reproducible_offline: machine-dependent`; source `evals/results/ingestion-benchmark.json`).
<!-- generated:end ingestion-benchmark -->

## Development

```bash
make check   # every offline gate: lock, ruff, mypy, pytest, boundaries, scans, README drift, results, pre-registration lock
make demo    # the offline demo CI also runs
make report  # re-render the generated README blocks from evals/results
```

## License

MIT — see [`LICENSE`](LICENSE).
