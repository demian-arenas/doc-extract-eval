# Contributing

## Development Setup

Python 3.12 is pinned in `.python-version` and managed with [`uv`](https://docs.astral.sh/uv/).

```bash
make setup    # install locked dev dependencies + activate tools/git-hooks pre-commit hook
make check    # run all offline CI gates (lint, format, mypy, pytest, hygiene, drift, verify-results, lock check)
make demo     # offline end-to-end demo (< 60s, zero network calls)
```

## Architectural & Evaluation Invariants

1. **Product vs. evaluation boundary:** Code under `src/doc_extract_eval/` must never import from
   `evals/`, `data/`, or `tools/`. Enforced by `python -m tools.check_boundaries`.
2. **Deterministic vs. LLM boundary:** Deterministic code owns streaming OOXML/text ingestion,
   hostile-input limits, `Decimal` monetary arithmetic, schema validation, citation verification,
   and content-addressed run identity. Hidden rows, columns, and sheets are excluded from extracted
   line items and surfaced as findings.
3. **Evaluation integrity:** Never hand-edit metrics in `README.md`, `docs/results.md`, or
   `evals/results/`. Run `python -m evals report` to re-render tables and SVGs, and keep
   `evals/preregistration.lock.json` and frozen v1 hashes intact.
4. **Offline-first CI & data hygiene:** Default CI runs strictly offline (`deterministic` + `replay`)
   at zero API cost. Never commit API keys, raw external documents (`data/external/`), or external
   cassettes (`evals/cassettes/external/`). `tools/scan_secrets.py` checks for PII/secrets/local
   paths, and `tools/scan_confidentiality.py` enforces the salted domain-scope filter used to keep
   synthetic fixtures and external dataset subsets within the neutral B2B procurement domain
   (set `DEE_LOCAL_DENYLIST` to a local, never-committed term list; the committed denylists hold
   no entries).
