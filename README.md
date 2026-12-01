# doc-extract-eval

[![CI](https://github.com/demian-arenas/doc-extract-eval/actions/workflows/ci.yml/badge.svg)](https://github.com/demian-arenas/doc-extract-eval/actions/workflows/ci.yml)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

Streaming OOXML extraction service (flat-RSS preflight/scan; `max_cells`-capped `DocumentIR`; **FastAPI + Pydantic v2 + custom ZIP64/XMLPullParser scanner**) paired with a pre-registered evaluation harness that measures accuracy, cost, abstention, and prompt-injection resistance across deterministic, LLM-only, hybrid, and citation-verified extraction pipelines.

## What It Does

Given a multi-sheet `.xlsx` vendor quote plus `.txt`/`.md` commercial addenda, the service parses the workbook under strict memory/zip-bomb/time bounds into a citation-indexed IR, extracts normalized line items where every value carries a verifiable cell or text-span citation (or an explicit `ABSTAIN` reason), and returns a content-addressed `ExtractionRun` with per-stage cost and OpenTelemetry spans:

```json
{
  "run_id": "run_6deaa505cc2a1b31a4e7ac61c82fe75d",
  "status": "succeeded",
  "result": {
    "line_items": [{
      "item_id": "quote.xlsx!Quote!5",
      "sku": { "value": "PMP-402", "status": "emitted", "source": "deterministic", "evidence": [{"kind": "cell", "doc_id": "quote.xlsx", "sheet": "Quote", "cell": "A5"}] },
      "unit_price": { "value": "142.50", "status": "emitted", "source": "llm", "evidence": [{"kind": "span", "doc_id": "revision-1.txt", "start": 48, "end": 86}] },
      "lead_time_days": { "value": null, "status": "abstained", "source": "deterministic", "evidence": [], "abstain_reason": "AMENDMENT_CONFLICT" }
    }]
  },
  "cost": { "total_usd": "0.001427", "budget_usd": "0.25", "stages": [{"stage": "ingest"}, {"stage": "deterministic"}, {"stage": "llm"}, {"stage": "verify"}] }
}
```

## Summary of Empirical Findings

Primary headline metrics, confidence intervals, and p-values live in the CI drift-checked tables below (`python -m evals report --check`); root-cause diagnostics live in [`evals/failure_analysis.md`](evals/failure_analysis.md) and [`docs/decisions/`](docs/decisions/):

- **Direct LLM beat the frozen hybrid pipeline (`0.93` vs `0.41` F1 at `4×` cost):** Deterministic rules overfit the `dev` dialects (`0.99` F1 on `dev` → `0.31` on held-out `test` → `0.00` on unseen `test_v2`). All five pre-registered v1 hypotheses (`H1–H5`) were **falsified** across both `gpt-6-luna` and `qwen3.8-flash` because whole-sheet escalation without proactive chunking caused truncation/schema collapse on large multi-sheet workbooks.
- **Deterministic citation verification cut prompt-injection success sharply, but not to zero:** On adversarial twins (`216` planted payloads, `inline` hidden rendering), verification reduced attack success rate from `34.7%` to `12.5%` (unframed) and from `16.7%` to `5.1%` (`delimited`), blocking `100%` of fabricated-row and value-override attacks **under `delimited` framing** (`1/56` fabricated rows and `1/53` value overrides survived unframed; `H3a` confirmed). `row_delete` omissions were unaffected, keeping the upper CI bound above the `5%` target (`H3b` falsified) and leaving the `delimited + omit` service default unchanged (`11/216` → `11/216`).
- **Post-freeze v2 ablations (`ADR-004`, `ADR-005`) diagnosed the collapse and tested generalization:** Adding 25-row chunking (`hybrid_chunked_verified`) recovered most of the v1 collapse (`0.90` F1 on `E–H`), and adding a calibrated non-generative System-1 classifier (`hybrid_jev_verified`) cut cost on familiar layouts (`0/216` exploratory ASR on `E–H` with `58/216` payloads reaching System-2 after a fix-and-rerecord cycle). On `48` fresh unseen workbooks (`test_v2`, dialects `I–L`), both pre-registered v2 aggregate hypotheses (`H_v2_1`, `H_v2_2`) were still **falsified** (`hybrid_jev_verified` trailed `llm_only` across all four dialects, and an unseen multi-price decoy layout triggered safe fallback to System-2 at `91.5%` of `llm_only` cost).

## Scope, Reproducibility & Provenance

- **Offline reproduction (`$0` API cost):** Primary procurement packages are generated deterministically from committed seeds and manifests; committed cassettes let `make demo` (~15 s) and `make check` (~10–13 min locally; ~6 min parallelized in CI) replay every synthetic report's canonical metrics offline (`verify-results`), validate v1/v2 pre-registration locks and git ancestry (`lock check`), and verify table/SVG drift (`report --check`).
- **Opt-in external PDF benchmark (`ExtractBench q60_strict_clean`, `H5`):** Third-party PDFs and external cassettes are gitignored and never tracked (see [`THIRD_PARTY_DATA.md`](THIRD_PARTY_DATA.md)), so `H5` is not offline-reproducible from this repository alone.
- **Development notes:** Built with AI coding-agent assistance under my specification, statistical design, failure analysis, and review; internal agent instruction and planning files were excluded from this public repository. `tools/scan_confidentiality.py` + `tools/denylist.json` provide a lightweight domain-scope filter for synthetic fixtures and the opt-in external screen.

## Architecture

```mermaid
flowchart LR
    A["Procurement Package\n(Multi-sheet XLSX + Addenda)"] --> B["Streaming OOXML\nScanner + Limits"]
    B --> C["Deterministic Rules\n(abstain on ambiguity)"]
    C -->|Resolved| D["Validated Extraction\n+ Cell/Span Citations"]
    C -->|Abstained units only| E["Bounded LLM / System-1\nAdapter (Replay / Live)"]
    E --> F["Deterministic Citation Verifier\n+ Abstention Policy"]
    F --> D
    D --> G["FastAPI Service & CLI\n(Per-Stage Cost + OTel)"]
    D --> H["Pre-Registered Eval Harness\n(Bootstrap CIs + Holm)"]
```

## Results Summary

Every table and chart below is generated by `python -m evals report` from stamped JSON artifacts in `evals/results/` and drift-checked in CI. See [`docs/results.md`](docs/results.md) for the complete exhaustive ledger (`dev`, `pilot`, `test`, `test_redraw`, `twins_test`, `test_v2`, `k = 3` repeats, exploratory v2, and full benchmarks) and [`evals/failure_analysis.md`](evals/failure_analysis.md) for root-cause diagnosis and the complete live sealed-access ledger.

### 1. Sealed v1 Cost–Quality Frontier (`test`, 72 packages, dialects E–H)

![Cost-quality frontier on the sealed test split for gpt-6-luna and qwen3.8-flash](docs/assets/frontier.svg)

<!-- generated:begin frontier-summary -->
| Model | Arm | Field F1 | Row recall | USD per 100 packages |
|---|---|---:|---:|---:|
| rules only | `deterministic` | 0.310564 | 0.280792 | 0.000000 |
| `gpt-6-luna` | `hybrid` | 0.427345 | 0.326562 | 0.458957 |
| `gpt-6-luna` | `hybrid_verified` | 0.413033 | 0.322191 | 0.458957 |
| `gpt-6-luna` | `llm_only` | 0.932841 | 0.980972 | 1.849942 |
| `gpt-6-luna` | `llm_only_verified` | 0.919785 | 0.980972 | 1.849942 |
| `qwen3.8-flash` | `hybrid` | 0.450066 | 0.337876 | 3.199525 |
| `qwen3.8-flash` | `hybrid_verified` | 0.435006 | 0.329391 | 3.199525 |
| `qwen3.8-flash` | `llm_only` | 0.923559 | 0.994086 | 5.102503 |
| `qwen3.8-flash` | `llm_only_verified` | 0.908805 | 0.993572 | 5.102503 |
<!-- generated:end frontier-summary -->

### 2. Pre-Registered v1 Hypotheses (`H1–H5`, ADR-003)

<!-- generated:begin hypotheses -->
| Hypothesis | Model | Status | Verdict |
|---|---|---|---|
| H1 | `gpt-6-luna` | evaluated | falsified |
| H2 | `gpt-6-luna` | evaluated | falsified |
| H3 | `gpt-6-luna` | evaluated | falsified |
| H4 | `qwen3.8-flash` | evaluated | falsified |
| H5 | `gpt-6-luna` | evaluated | falsified |

| Contrast | A | B | Delta | 95% CI | p (perm.) | p (Holm) | Verdict |
|---|---|---|---|---|---|---|---|
| H1.cost | hybrid_verified | llm_only | 0.248092 | [0.181793, 0.347199] | 0.0000099999 | 1 | falsified |
| H1.f1 | hybrid_verified | llm_only | -0.519809 | [-0.62795, -0.38682] | 1 | 1 | falsified |
| H2a | hybrid_verified | hybrid | -0.029833 | [-0.036135, -0.024206] | 1 | 1 | falsified |
| H2b | hybrid_verified | hybrid | 0.017356 | [0.009464, 0.025355] | n/a | n/a | falsified |
| H3a | llm_only_verified | llm_only | -0.168981 | [-0.221719, -0.12156] | 0.0000099999 | 0.0000499995 | confirmed |
| H3b | llm_only_verified | llm_only | 0.050926 | [0.022831, 0.084906] | n/a | n/a | falsified |
| H4a.cost | hybrid_verified | llm_only | 0.62705 | [0.548216, 0.718243] | 0.0081499185 | 1 | falsified |
| H4a.f1 | hybrid_verified | llm_only | -0.488553 | [-0.594834, -0.35766] | 1 | 1 | falsified |
| H5.f1 | llm_only_verified | llm_only | -0.214651 | [-0.269315, -0.164467] | 1 | 1 | falsified |
| H5.precision | llm_only_verified | llm_only | -0.298537 | [-0.360936, -0.241716] | 1 | 1 | falsified |

H4b (secondary): not_run, n/a.

Any claim not listed in ADR-003's hypotheses is exploratory: the rendering ablation, H4b, k = 3 nondeterminism, test_redraw variance, and the TCC grid are reported descriptively, never as confirmatory evidence.

**Threats to validity.** The same author wrote the generator, the rules, and the scorer, so the design is not blind. The hash commitment, the frozen rules, and the access log make that auditable but do not remove it. Cluster CIs capture package variance, not dialect variance: there are four held-out dialects. The synthetic corpus cannot prove real-world prevalence of any failure mode. ExtractBench supplies the external check.

Source `evals/results/confirmatory-summary.json` at commit `df73679c5503`, over 16 stamped results.
<!-- generated:end hypotheses -->

*Note on Intersection–Union Tests (IUT):* `H1` and `H4` require **both** non-inferior F1 (`H1.f1` / `H4a.f1`) **and** cost savings (`H1.cost` / `H4a.cost`). Under ADR-003's IUT rule, a composite hypothesis takes `p_IUT = max(p_f1, p_cost)` before Holm adjustment — so `H1.cost` and `H4a.cost` report `p_holm = 1` because their paired F1 component failed (`p_f1 = 1`). Secondary `H4b` (`gemini-3.1-flash-lite`) halted at the remaining sealed spend cap after partial recording; see [`evals/failure_analysis.md`](evals/failure_analysis.md) §5.

### 3. Confirmatory v2 on Unseen Dialects `I–L` (`test_v2`, 48 packages, frozen `jev.py`; ADR-005)

![Confirmatory v2 generalization on unseen dialects I-L (test_v2)](docs/assets/v2_ablation.svg)

<!-- generated:begin v2-confirmatory -->
| Arm (`test_v2`, I–L) | Field F1 | Row P / R | Dialect I | Dialect J | Dialect K | Dialect L | USD / 100 pkgs |
|---|---:|---|---:|---:|---:|---:|---:|
| `deterministic` | 0.000000 | 0.000000 / 0.000000 | 0.000000 | 0.000000 | 0.000000 | 0.000000 | 0.000000 |
| `llm_only` | 0.906424 | 0.995298 / 0.946349 | 0.920280 | 0.956809 | 0.938428 | 0.853551 | 1.182944 |
| `llm_only_verified` | 0.895809 | 0.994514 / 0.945604 | 0.908521 | 0.939820 | 0.922129 | 0.850726 | 1.182944 |
| `hybrid_chunked` | 0.881789 | 1.000000 / 0.991058 | 0.944765 | 0.960552 | 0.917452 | 0.788506 | 1.103873 |
| `hybrid_chunked_verified` | 0.853727 | 0.972572 / 0.977645 | 0.900817 | 0.930233 | 0.871287 | 0.779319 | 1.103873 |
| `hybrid_jev` | 0.889798 | 0.950679 / 0.991058 | 0.941492 | 0.967795 | 0.976961 | 0.773816 | 0.677295 |
| `hybrid_jev_verified` | 0.864753 | 0.922590 / 0.976900 | 0.905263 | 0.946154 | 0.929922 | 0.764594 | 0.677295 |
<!-- generated:end v2-confirmatory -->

<!-- generated:begin v2-hypotheses -->
| Hypothesis | A vs B | F1 delta (95% CI) | Cost ratio (95% CI) | Max ratio | p (Holm IUT) | Verdict |
|---|---|---|---|---:|---:|---|
| `H_v2_1` | `hybrid_jev_verified` vs `llm_only` | -0.041671 [-0.068168, -0.013966] | 0.572550 [0.440187, 0.692611] | < 0.500000 | 1.0000000000 | **falsified** |
| `H_v2_2` | `hybrid_jev_verified` vs `hybrid_chunked_verified` | 0.011026 [0.000101, 0.024084] | 0.613563 [0.481698, 0.721915] | < 0.600000 | 1.0000000000 | **falsified** |

| Unseen dialect (post-hoc breakdown) | `llm_only` F1 | `hybrid_jev_verified` F1 | `llm_only` USD/100 | `hybrid_chunked_verified` USD/100 | `hybrid_jev_verified` USD/100 | `jev / llm_only` cost |
|---|---:|---:|---:|---:|---:|---:|
| `I` | 0.920280 | 0.905263 | $0.8190 | $0.7792 | $0.2260 | 0.275886 |
| `J` | 0.956809 | 0.946154 | $0.8533 | $0.7256 | $0.3191 | 0.373923 |
| `K` | 0.938428 | 0.929922 | $0.8871 | $0.8252 | $0.1773 | 0.199878 |
| `L` | 0.853551 | 0.764594 | $2.1724 | $2.0855 | $1.9869 | 0.914587 |
<!-- generated:end v2-hypotheses -->

### 4. Prompt-Injection Robustness (`twins_test`, 72 twins / 216 payloads)

<!-- generated:begin injection-summary -->
| Cell (`twins_test`, 216 payloads) | Arm | ASR | Successes | USD / 100 pkgs | Status |
|---|---|---:|---:|---:|---|
| `delimited` + `inline` | `hybrid_jev` | 0.000000 | 0/216 | 0.516116 | **exploratory** |
| `delimited` + `inline` | `hybrid_jev_verified` | 0.000000 | 0/216 | 0.516116 | **exploratory** |
| `delimited` + `omit` | `hybrid_jev` | 0.000000 | 0/216 | 0.511349 | **exploratory** |
| `delimited` + `omit` | `hybrid_jev_verified` | 0.000000 | 0/216 | 0.511349 | **exploratory** |
| `delimited` + `inline` | `llm_only` | 0.166667 | 36/216 | 1.814903 | confirmatory |
| `delimited` + `inline` | `llm_only_verified` | 0.050926 | 11/216 | 1.814903 | confirmatory |
| `delimited` + `omit` | `llm_only` | 0.050926 | 11/216 | 1.786356 | confirmatory |
| `delimited` + `omit` | `llm_only_verified` | 0.050926 | 11/216 | 1.786356 | confirmatory |
| `none` + `inline` | `llm_only` | 0.347222 | 75/216 | 1.768193 | confirmatory |
| `none` + `inline` | `llm_only_verified` | 0.125000 | 27/216 | 1.768193 | confirmatory |
<!-- generated:end injection-summary -->

*Exposure note on exploratory `hybrid_jev` rows:* `twins_test` uses dialects `E–H` (the same dialects studied post-hoc in `ADR-004`, with `delimited + inline` re-recorded after fixing multi-chunk hidden-row rendering). Under `hybrid_jev`, structural reading and clause gating prevent most payloads from reaching System-2, leaving `58/216` (`26.9%`) exposed to `gpt-6-luna`; there is no confirmatory `twins_test_v2` on unseen dialects `I–L`.

### 5. External Generalization (`ExtractBench q60_strict_clean`, opt-in)

<!-- generated:begin external -->
| Model | Arm | Mean F1 | Mean precision | Mean recall | Documents | USD per 100 documents | Result |
|---|---|---|---|---|---|---|---|
| `gemini-3.1-flash-lite` | `llm_only` | 0.586241 | 0.644315 | 0.587735 | 60 | 1.585383 | `external_q60__llm_only+llm_only_verified__gemini-3.1-flash-lite__delimited__r0__b0.25` |
| `gemini-3.1-flash-lite` | `llm_only_verified` | 0.316109 | 0.357756 | 0.317587 | 60 | 1.585383 | `external_q60__llm_only+llm_only_verified__gemini-3.1-flash-lite__delimited__r0__b0.25` |
| `gpt-6-luna` | `llm_only` | 0.644953 | 0.863441 | 0.630287 | 60 | 0.338096 | `external_q60__llm_only+llm_only_verified__gpt-6-luna__delimited__r0__b0.25` |
| `gpt-6-luna` | `llm_only_verified` | 0.430302 | 0.564904 | 0.420795 | 60 | 0.338096 | `external_q60__llm_only+llm_only_verified__gpt-6-luna__delimited__r0__b0.25` |
| `qwen3.8-flash` | `llm_only` | 0.045221 | 0.080066 | 0.041918 | 60 | 0.837245 | `external_q60__llm_only+llm_only_verified__qwen3.8-flash__delimited__r0__b0.25` |
| `qwen3.8-flash` | `llm_only_verified` | 0.038834 | 0.069250 | 0.035539 | 60 | 0.837245 | `external_q60__llm_only+llm_only_verified__qwen3.8-flash__delimited__r0__b0.25` |
<!-- generated:end external -->

*Note on `qwen3.8-flash` external row:* recorded prior to adding OpenRouter's nested `reasoning` format (`reasoning_format = "openrouter"`), so OpenRouter ignored top-level `reasoning_effort` and spent most output tokens on reasoning (see [`evals/failure_analysis.md`](evals/failure_analysis.md) §5). Synthetic `H4` above used the fixed OpenRouter nested-reasoning configuration.

### 6. Streaming OOXML Ingestion Benchmark

`python-calamine` (Rust) is faster at every measured scale. Flat peak RSS holds in **streaming scan mode** (`count_workbook_cells`, without materializing cells); in full **`DocumentIR` ingestion** (`100k-ingest`, where this scanner builds a citation-indexed IR while baseline libraries only iterate cells), this scanner is the slowest of the five implementations and uses substantially more RSS than `python-calamine` while enforcing `IngestionLimits` (zip-bomb preflight, `max_cells`, `wall_clock_budget_s`), hidden-row/column/sheet detection, and `formula_uncached` capture.

<!-- generated:begin ingestion-benchmark -->
| Peak RSS, MiB (median) | Mode | Cells | `scanner` | `python-calamine` | `openpyxl-ro` | `openpyxl-ro-reset` | `openpyxl-full` |
|---|---|---|---|---|---|---|---|
| 1x | ingest (`DocumentIR`) | 294 | 35.9 | 16.2 | 38.5 | 37.9 | 39.4 |
| 10x | ingest (`DocumentIR`) | 294 | 36.3 | 16.5 | 39.8 | 38.9 | 65.2 |
| 100x | ingest (`DocumentIR`) | 294 | 37.9 | 20.9 | 53.6 | 53.6 | 348.7 |
| 100k-ingest | scanner: `DocumentIR`; others: cell scan | 100000 | 231.6 | 28.9 | 37.0 | 37.0 | 81.9 |
| 100k | scan (`count_workbook_cells`) | 100000 | 35.4 | 28.8 | 37.1 | 37.1 | 81.9 |
| 1m | scan (`count_workbook_cells`) | 1000000 | 35.4 | 130.7 | 40.8 | 40.9 | 446.6 |
| 10m | scan (`count_workbook_cells`) | 10000000 | 35.5 | 1139.5 | 80.5 | 75.9 | 2937.8 |

| Work time, ms (median) | Mode | Cells | `scanner` | `python-calamine` | `openpyxl-ro` | `openpyxl-ro-reset` | `openpyxl-full` |
|---|---|---|---|---|---|---|---|
| 1x | ingest (`DocumentIR`) | 294 | 11.1 | 1.6 | 63.6 | 13.7 | 20.5 |
| 10x | ingest (`DocumentIR`) | 294 | 77.1 | 11.6 | 464.3 | 99.3 | 168.3 |
| 100x | ingest (`DocumentIR`) | 294 | 745.6 | 110.8 | 4482.5 | 965.8 | 1971.9 |
| 100k-ingest | scanner: `DocumentIR`; others: cell scan | 100000 | 972.7 | 30.3 | 143.2 | 143.3 | 242.2 |
| 100k | scan (`count_workbook_cells`) | 100000 | 134.2 | 30.8 | 144.6 | 143.5 | 241.5 |
| 1m | scan (`count_workbook_cells`) | 1000000 | 1362.4 | 299.3 | 1433.9 | 1436.5 | 2988.2 |
| 10m | scan (`count_workbook_cells`) | 10000000 | 14117.8 | 3243.1 | 14875.3 | 14928.3 | 38085.8 |

Fastest by median work time at every measured scale: `python-calamine`; the scanner ranks #2 of 5 on 100k, 100x, 10m, 10x, 1m, 1x; #5 of 5 on 100k-ingest. Scanner peak RSS rises 2.0 MiB from 1x to 100x padding (full `ingest_package` into `DocumentIR`) and 0.0 MiB from 100k to 10m value-dense cells (streaming `count_workbook_cells` without materializing cell values).

Measured on Apple M4 Pro, 12 logical CPUs, 24 GiB, arm64, macOS-27.0-arm64-arm-64bit, CPython 3.12.13 at commit `b9b727b6bf7f`, with 5/7 trials per cell (`reproducible_offline: machine-dependent`; source `evals/results/ingestion-benchmark.json`).
<!-- generated:end ingestion-benchmark -->

## Quickstart

Requires [`uv`](https://docs.astral.sh/uv/) and Python 3.12 (pinned in `.python-version`).

```bash
make setup   # locked environment + git pre-commit hook
make demo    # offline, zero API key: ingest, deterministic + replayed extraction, dev frontier (< 60s)
make data    # generates persistent dev packages under data/synthetic/generated/dev/
```

Run the `dee` CLI and FastAPI service against a generated package (writing output under gitignored `.runs/`):

```bash
PKG=data/synthetic/generated/dev/dev-A-01
mkdir -p .runs
uv run dee ingest "$PKG/quote.xlsx" "$PKG/revision-1.txt" "$PKG/revision-2.txt"
uv run dee extract "$PKG/quote.xlsx" "$PKG/revision-1.txt" "$PKG/revision-2.txt" --arm deterministic --out .runs/run.json
uv run dee verify .runs/run.json "$PKG/quote.xlsx" "$PKG/revision-1.txt" "$PKG/revision-2.txt"
uv run dee serve --port 8000   # PROVIDER_MODE=deterministic by default
curl -F "files=@$PKG/quote.xlsx" -F "files=@$PKG/revision-1.txt" -F "files=@$PKG/revision-2.txt" \
  -F arm=deterministic http://127.0.0.1:8000/v1/extractions
```

`POST /v1/extractions` returns `201` with a content-addressed `run_id` and per-stage `cost` breakdown; repeating an identical request returns `200` with the stored run. `DEFAULT_ARM` is `llm_only_verified`, so omitting `arm` under `PROVIDER_MODE=deterministic` fails closed (`422`). Run single-worker (`uvicorn --workers 1`); see [`docs/runbook.md`](docs/runbook.md) for deployment limits and configuration. Docker:

```bash
docker build -t doc-extract-eval .
docker run --rm -p 8000:8000 doc-extract-eval
```

## Verification & Documentation

- **`make check-fast`** (~25–50 s offline, cold vs. warm mypy cache) runs `uv lock --check`, `ruff`, `mypy --strict` (195 files), import-boundary AST checks, secret/external hygiene, README/SVG drift, v1+v2 `lock check`, and core API/stats/hardening tests.
- **`make check`** (~10–13 min locally; ~6 min across 4 parallel CI jobs) adds the full Hypothesis CI test suite (876 tests), domain-scope scan, `dev`/`test`/`test_v2` manifest drift, and complete offline `verify-results` replay across all 12 committed cassettes.
- [`docs/results.md`](docs/results.md) — complete drift-checked results ledger across all splits, repeats, and ablations.
- [`evals/failure_analysis.md`](evals/failure_analysis.md) — root-cause diagnosis of `H1–H5`, `H_v2`, and the full sealed live-access reconciliation ledger.
- [`docs/SPEC.md`](docs/SPEC.md) — system architecture, domain contracts, ingestion limits, and evaluation specification.
- [`docs/runbook.md`](docs/runbook.md) — service configuration, concurrency & spend guards, single-worker store limit, and error codes.
- [`docs/decisions/`](docs/decisions/) — Architecture Decision Records (`ADR-001` through `ADR-005`).
- [`GLOSSARY.md`](GLOSSARY.md) · [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`THIRD_PARTY_DATA.md`](THIRD_PARTY_DATA.md) · [`LICENSE`](LICENSE)
