# doc-extract-eval

> **Work in Progress (Private Repository):** Currently under active build before public release. See [`docs/BUILD_PLAN.md`](docs/BUILD_PLAN.md) for the phased architecture and release gates.

Streaming document extraction service (**FastAPI + Pydantic v2**) with explicit deterministic boundaries, an auditable ground-truth evaluation harness, per-stage cost/latency API visibility, and OpenTelemetry tracing — built on 100% synthetic B2B procurement data.

## Planned Architecture

```mermaid
flowchart LR
    A["Synthetic Package\n(Multi-sheet XLSX + Addenda)"] --> B["Single-Pass Streaming\nOOXML Parser"]
    B --> C["Deterministic Rules\nSchema + Completeness + Idempotency"]
    C -->|Resolved| D["Validated Extraction\n+ Citations"]
    C -->|Ambiguous Fields| E["Bounded LLM Adapter\n(Deterministic Mock / Real Model)"]
    E --> F["Strict Pydantic v2 Gate\n+ Abstention Policy"]
    F --> D
    D --> G["Per-Stage Cost & Latency API\n+ OpenTelemetry"]
    D --> H["Auditable Ground-Truth\nEval Runner"]
```

## Design Principles

- **Deterministic code owns truth:** streaming parsing, memory bounds, schema validation, completeness scoring, and idempotency never depend on an LLM.
- **Zero-friction reproducibility:** default CI and demo run offline in `deterministic` mode with zero API keys; real model benchmarks are committed as labeled JSON artifacts.
- **Synthetic-only scope:** all fixtures are generated from fixed seeds using synthetic procurement/BOM scenarios.

## License

MIT — see [`LICENSE`](LICENSE).
