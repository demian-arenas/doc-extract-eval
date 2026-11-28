# doc-extract-eval

> **Work in Progress (Private Repository):** Currently under active build before public release. See [`docs/SPEC.md`](docs/SPEC.md) for the implementation contract and [`docs/BUILD_PLAN.md`](docs/BUILD_PLAN.md) for the phased build and release gates.

Bounded-memory document extraction service (**FastAPI + Pydantic v2**) with explicit deterministic boundaries, deterministic citation verification, an auditable pre-registered evaluation harness, per-stage cost/latency API visibility, and OpenTelemetry tracing — built on 100% synthetic B2B procurement data.

## Planned Architecture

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

<!-- generated:begin frontier -->
| Split | Arm | Field F1 | Row recall | USD per 100 packages | Mode | Result |
|---|---|---|---|---|---|---|
| dev | `deterministic` | 0.991742 | 1.000000 | 0.000000 | replay | `dev__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| dev | `hybrid` | 0.977953 | 1.000000 | 0.263592 | replay | `dev__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| dev | `hybrid_verified` | 0.977778 | 1.000000 | 0.263592 | replay | `dev__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| dev | `llm_only` | 0.937046 | 0.971054 | 1.072425 | replay | `dev__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| dev | `llm_only_verified` | 0.923839 | 0.971054 | 1.072425 | replay | `dev__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| pilot | `llm_only` | 0.943507 | 0.990536 | 1.080425 | replay | `pilot__llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| pilot | `llm_only_verified` | 0.931477 | 0.990536 | 1.080425 | replay | `pilot__llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
<!-- generated:end frontier -->

## Development

Requires [`uv`](https://docs.astral.sh/uv/); Python 3.12 is pinned in `.python-version`.

```bash
make setup   # locked environment + git pre-commit hook (core.hooksPath=tools/git-hooks)
make check   # every offline gate: lock, ruff, mypy, pytest, boundaries, scans, README drift, results, pre-registration lock
```

## License

MIT — see [`LICENSE`](LICENSE).
