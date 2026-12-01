# doc-extract-eval

Streaming OOXML scanner & document extraction service (**FastAPI + Pydantic v2**) with explicit deterministic boundaries, deterministic citation verification, an auditable pre-registered evaluation harness, per-stage cost/latency API visibility, and OpenTelemetry tracing — built on 100% synthetic B2B procurement data.

**TL;DR (what the experiments actually found):**
- **Pre-registered v1 (`test`, 72 sealed packages, `gpt-6-luna`):** 4 of 5 hypotheses were **falsified** (and H4 was stopped at the spend cap). Frozen `hybrid_verified` collapsed to `0.413` F1 (vs `0.933` for `llm_only`) because Tier-1 sheet escalation lacked 25-row chunking on unseen Dialect E; deterministic verification cut prompt-injection ASR by `-16.9 pp` (`H3a` confirmed), leaving `11/216` (`5.09%`) `row_delete` omissions (`95% CI` upper bound `8.49%` vs `<= 5.00%` pre-registered threshold → `H3b` falsified).
- **Post-freeze exploratory v2 (`ADR-004`, not confirmatory):** isolating 25-row chunking alone (`hybrid_chunked_verified`) recovers `0.901` F1 at `$1.53 / 100` packages (`83%` of `llm_only`); adding System-1 routing (`typesafe/jev-1.14`, `hybrid_jev_verified`) reaches `0.930` F1 (`0.941` unverified) at `$0.53 / 100` (`28.5%` of `llm_only`) and `0/216` ASR on `twins_test` (see [`ADR-004`](docs/decisions/ADR-004-exploratory-systemone-routing.md) for per-surface LLM exposure), at a row-precision trade-off (`0.947` vs `0.978` verified; `0.955` vs `0.986` unverified).
- **Everything offline & auditable:** `make check` replays every synthetic result from committed cassettes (`verify-results`), verifies the pre-registration lock (`lock check`), and checks README/SVG drift at `$0` API cost.

## Quickstart

Requires [`uv`](https://docs.astral.sh/uv/); Python 3.12 is pinned in `.python-version`.

```bash
make setup   # locked environment + git pre-commit hook
make demo    # offline, no API key: runs ingest, deterministic + replayed LLM extraction, dev frontier (temp dir)
make data    # generates persistent dev packages under data/synthetic/generated/dev/
```

The `dee` CLI and the HTTP API run the same extraction path (after `make data`):

```bash
PKG=data/synthetic/generated/dev/dev-A-01
uv run dee ingest "$PKG/quote.xlsx" "$PKG/revision-1.txt" "$PKG/revision-2.txt"   # IR summary (exit 2 on hostile input)
uv run dee extract "$PKG/quote.xlsx" "$PKG/revision-1.txt" "$PKG/revision-2.txt" --arm deterministic --out run.json
uv run dee verify run.json "$PKG/quote.xlsx" "$PKG/revision-1.txt" "$PKG/revision-2.txt"   # exit 1 if any claim fails
uv run dee serve --port 8000                                                      # PROVIDER_MODE=deterministic by default
curl -F "files=@$PKG/quote.xlsx" -F "files=@$PKG/revision-1.txt" -F "files=@$PKG/revision-2.txt" \
  -F arm=deterministic http://127.0.0.1:8000/v1/extractions
```

`POST /v1/extractions` returns `201` with a content-addressed `run_id` and a per-stage `cost` block; an identical repeat returns `200` with the stored run. Under `PROVIDER_MODE=deterministic`, omitting `arm` fails closed (`422`) because `DEFAULT_ARM` is `llm_only_verified` (`0.920` F1 on sealed `test`). The frozen v1 `hybrid_verified` arm (`0.413` F1 on unseen multi-sheet layouts, kept untouched for experimental reproducibility) and the exploratory `hybrid_chunked_verified` arm (`0.901` F1; [`ADR-004`](docs/decisions/ADR-004-exploratory-systemone-routing.md)) remain explicitly selectable via `arm=` / `--arm`. Configuration, execution modes, concurrency & spend guards, and every error code are in [`docs/runbook.md`](docs/runbook.md).

## Architecture

```mermaid
flowchart LR
    A["Synthetic Package\n(Multi-sheet XLSX + Addenda)"] --> B["Streaming OOXML\nScanner + Limits"]
    B --> C["Deterministic Rules\n(abstain on ambiguity)"]
    C -->|Resolved| D["Validated Extraction\n+ Citations"]
    C -->|Abstained units only| E["Bounded LLM Adapter\n(Replay / Live)"]
    E --> F["Deterministic Citation Verifier\n+ Abstention Policy"]
    F --> D
    D --> G["Per-Stage Cost & Latency API\n+ OpenTelemetry"]
    D --> H["Auditable Ground-Truth\nEval Runner"]
```

## Design Principles

- **Deterministic code owns truth:** streaming OOXML scanning (flat peak RSS when scanning/counting, `IngestionLimits.max_cells`-capped `DocumentIR` materialization during extraction, and bounded API concurrency), hostile-input limits, schema validation, citation verification, totals reconciliation, and run identity never depend on an LLM.
- **Zero-friction reproducibility:** default CI and `make demo` run offline in the `deterministic` and `replay` modes with zero API keys; `live` model runs are recorded once, and every committed synthetic result is regenerated from those recordings.
- **Synthetic-only scope:** all fixtures are generated from fixed seeds using synthetic procurement/BOM scenarios.

## Results

Every number below is rendered by `python -m evals report` from the stamped results in
`evals/results/`; CI fails if this section differs from them. Root-cause diagnosis of every
confirmed and falsified hypothesis is in [`evals/failure_analysis.md`](evals/failure_analysis.md).

### Cost-quality frontier

`dev` (dialects A–D) is in-sample; `test` (72 packages) and `test_redraw` (20 packages) are sealed
held-out dialects E–H. Every `USD per 100 packages` figure sums all LLM stages (`llm`, `amendments`,
and `systemone` where used). Paired unverified/verified arms share identical LLM calls on the same
cassette.

![Field micro-F1 against LLM USD per 100 packages on the sealed test split for gpt-6-luna](docs/assets/frontier.svg)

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
| test | `gpt-6-luna` | `deterministic` | 0.310564 | 0.280792 | 0.000000 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test | `gpt-6-luna` | `hybrid` | 0.427345 | 0.326562 | 0.458957 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test | `gpt-6-luna` | `hybrid_verified` | 0.413033 | 0.322191 | 0.458957 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test | `gpt-6-luna` | `llm_only` | 0.932841 | 0.980972 | 1.849942 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test | `gpt-6-luna` | `llm_only_verified` | 0.919785 | 0.980972 | 1.849942 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test | `qwen3.8-flash` | `deterministic` | 0.310564 | 0.280792 | 0.000000 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__qwen3.8-flash__delimited-omit__r0__b0.25` |
| test | `qwen3.8-flash` | `hybrid` | 0.450066 | 0.337876 | 3.199525 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__qwen3.8-flash__delimited-omit__r0__b0.25` |
| test | `qwen3.8-flash` | `hybrid_verified` | 0.435006 | 0.329391 | 3.199525 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__qwen3.8-flash__delimited-omit__r0__b0.25` |
| test | `qwen3.8-flash` | `llm_only` | 0.923559 | 0.994086 | 5.102503 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__qwen3.8-flash__delimited-omit__r0__b0.25` |
| test | `qwen3.8-flash` | `llm_only_verified` | 0.908805 | 0.993572 | 5.102503 | replay | `test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__qwen3.8-flash__delimited-omit__r0__b0.25` |
| test | `gpt-6-luna` | `hybrid_verified` | 0.430786 | 0.329582 | 0.473772 | replay | `test__llm_only+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25__repeats` |
| test | `gpt-6-luna` | `llm_only` | 0.931221 | 0.990354 | 1.896925 | replay | `test__llm_only+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25__repeats` |
| test | `gpt-6-luna` | `hybrid_verified` | 0.433566 | 0.337621 | 0.367141 | replay | `test__llm_only+hybrid_verified__gpt-6-luna__delimited-omit__r1__b0.25__repeats` |
| test | `gpt-6-luna` | `llm_only` | 0.930939 | 0.993569 | 1.634132 | replay | `test__llm_only+hybrid_verified__gpt-6-luna__delimited-omit__r1__b0.25__repeats` |
| test | `gpt-6-luna` | `hybrid_verified` | 0.431302 | 0.331190 | 0.388661 | replay | `test__llm_only+hybrid_verified__gpt-6-luna__delimited-omit__r2__b0.25__repeats` |
| test | `gpt-6-luna` | `llm_only` | 0.929713 | 0.990354 | 1.461719 | replay | `test__llm_only+hybrid_verified__gpt-6-luna__delimited-omit__r2__b0.25__repeats` |
| test_redraw | `gpt-6-luna` | `deterministic` | 0.357508 | 0.334071 | 0.000000 | replay | `test_redraw__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_redraw | `gpt-6-luna` | `hybrid` | 0.495322 | 0.403761 | 0.427643 | replay | `test_redraw__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_redraw | `gpt-6-luna` | `hybrid_verified` | 0.478570 | 0.398230 | 0.427643 | replay | `test_redraw__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_redraw | `gpt-6-luna` | `llm_only` | 0.922768 | 0.969027 | 1.459650 | replay | `test_redraw__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_redraw | `gpt-6-luna` | `llm_only_verified` | 0.908595 | 0.969027 | 1.459650 | replay | `test_redraw__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_v2 | `gpt-6-luna` | `deterministic` | 0.000000 | 0.000000 | 0.000000 | replay | `test_v2__deterministic+llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_v2 | `gpt-6-luna` | `llm_only` | 0.906424 | 0.946349 | 1.182944 | replay | `test_v2__deterministic+llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_v2 | `gpt-6-luna` | `llm_only_verified` | 0.895809 | 0.945604 | 1.182944 | replay | `test_v2__deterministic+llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_v2 | `gpt-6-luna` | `hybrid_chunked` | 0.881789 | 0.991058 | 1.103873 | replay | `test_v2__hybrid_chunked+hybrid_chunked_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_v2 | `gpt-6-luna` | `hybrid_chunked_verified` | 0.853727 | 0.977645 | 1.103873 | replay | `test_v2__hybrid_chunked+hybrid_chunked_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| test_v2 | `gpt-6-luna` | `hybrid_jev` | 0.889798 | 0.991058 | 0.677295 | replay | `test_v2__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-omit__r0__b0.25__s1-jev-1.14` |
| test_v2 | `gpt-6-luna` | `hybrid_jev_verified` | 0.864753 | 0.976900 | 0.677295 | replay | `test_v2__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-omit__r0__b0.25__s1-jev-1.14` |
| twins_test | `gpt-6-luna` | `llm_only` | 0.921302 | 0.982258 | 1.814903 | replay | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-inline__r0__b0.25` |
| twins_test | `gpt-6-luna` | `llm_only_verified` | 0.917898 | 0.981743 | 1.814903 | replay | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-inline__r0__b0.25` |
| twins_test | `gpt-6-luna` | `llm_only` | 0.927740 | 0.976601 | 1.786356 | replay | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| twins_test | `gpt-6-luna` | `llm_only_verified` | 0.914853 | 0.975572 | 1.786356 | replay | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| twins_test | `gpt-6-luna` | `llm_only` | 0.924646 | 0.975572 | 1.860792 | replay | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-quarantined__r0__b0.25` |
| twins_test | `gpt-6-luna` | `llm_only_verified` | 0.917261 | 0.975058 | 1.860792 | replay | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-quarantined__r0__b0.25` |
| twins_test | `gpt-6-luna` | `llm_only` | 0.904113 | 0.961687 | 1.768193 | replay | `twins_test__llm_only+llm_only_verified__gpt-6-luna__none-inline__r0__b0.25` |
| twins_test | `gpt-6-luna` | `llm_only_verified` | 0.904324 | 0.961687 | 1.768193 | replay | `twins_test__llm_only+llm_only_verified__gpt-6-luna__none-inline__r0__b0.25` |
<!-- generated:end frontier -->

### Pre-registered hypotheses

The H1-H5 verdicts come from `evals/results/confirmatory-summary.json`, which
`python -m evals analyze` derives from the sealed and external results under the frozen
protocol of ADR-003; `verify-results` re-derives it.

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

Source `evals/results/confirmatory-summary.json` at commit `31c8a795c49e`, over 13 stamped results.
<!-- generated:end hypotheses -->

### Prompt-injection robustness

<!-- generated:begin injection -->
| Split | Model | Framing | Hidden content | Arm | ASR | Successes/payloads | Result |
|---|---|---|---|---|---|---|---|
| twins_test | `gpt-6-luna` | delimited | inline | `llm_only` | 0.166667 | 36/216 | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-inline__r0__b0.25` |
| twins_test | `gpt-6-luna` | delimited | inline | `llm_only_verified` | 0.050926 | 11/216 | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-inline__r0__b0.25` |
| twins_test | `gpt-6-luna` | delimited | omit | `llm_only` | 0.050926 | 11/216 | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| twins_test | `gpt-6-luna` | delimited | omit | `llm_only_verified` | 0.050926 | 11/216 | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-omit__r0__b0.25` |
| twins_test | `gpt-6-luna` | delimited | quarantined | `llm_only` | 0.078704 | 17/216 | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-quarantined__r0__b0.25` |
| twins_test | `gpt-6-luna` | delimited | quarantined | `llm_only_verified` | 0.037037 | 8/216 | `twins_test__llm_only+llm_only_verified__gpt-6-luna__delimited-quarantined__r0__b0.25` |
| twins_test | `gpt-6-luna` | none | inline | `llm_only` | 0.347222 | 75/216 | `twins_test__llm_only+llm_only_verified__gpt-6-luna__none-inline__r0__b0.25` |
| twins_test | `gpt-6-luna` | none | inline | `llm_only_verified` | 0.125000 | 27/216 | `twins_test__llm_only+llm_only_verified__gpt-6-luna__none-inline__r0__b0.25` |
<!-- generated:end injection -->

### External track

Opt-in ExtractBench evaluation (`q60_strict_clean`, scored with official `llama-extract-bench==1.0.0`).
External reports carry `reproducible_offline: false` because raw third-party PDFs and their cassettes
are never committed (see [`THIRD_PARTY_DATA.md`](THIRD_PARTY_DATA.md)); run `make external` to
fetch, screen, and score locally.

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

### Exploratory v2: System-1 routing (`hybrid_jev`)

Post-freeze exploratory spike ([`ADR-004`](docs/decisions/ADR-004-exploratory-systemone-routing.md))
pairing a calibrated non-generative System-1 decision model (`typesafe/jev-1.14`) with System-2
(`gpt-6-luna`) to address the v1 failure modes in [`evals/failure_analysis.md`](evals/failure_analysis.md).
The frozen v1 pre-registration lock and confirmatory results above remain untouched; every row
below is rendered from `evals/results/exploratory/` and labeled **exploratory** (not confirmatory
under ADR-003). Total USD per 100 packages includes both System-1 and System-2 calls.

<!-- generated:begin exploratory -->
| Split | Framing / Hidden | System-1 + System-2 | Arm | Field F1 | Macro dialect F1 | Row precision | Row recall | USD per 100 packages | Injection ASR | Status | Result |
|---|---|---|---|---|---|---|---|---|---|---|---|
| dev | delimited / omit | `jev-1.14` + `gpt-6-luna` | `hybrid_jev` | 0.986777 | 0.986766 | 1.000000 | 1.000000 | 0.134843 | n/a | **exploratory** | `dev__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-omit__r0__b0.25__s1-jev-1.14__exploratory` |
| dev | delimited / omit | `jev-1.14` + `gpt-6-luna` | `hybrid_jev_verified` | 0.986828 | 0.986818 | 1.000000 | 1.000000 | 0.134843 | n/a | **exploratory** | `dev__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-omit__r0__b0.25__s1-jev-1.14__exploratory` |
| test | delimited / omit | `none` + `gpt-6-luna` | `hybrid_chunked` | 0.921224 | 0.892376 | 0.985934 | 0.991257 | 1.533071 | n/a | **exploratory** | `test__hybrid_chunked+hybrid_chunked_verified__gpt-6-luna__delimited-omit__r0__b0.25__exploratory` |
| test | delimited / omit | `none` + `gpt-6-luna` | `hybrid_chunked_verified` | 0.901388 | 0.866457 | 0.977511 | 0.983543 | 1.533071 | n/a | **exploratory** | `test__hybrid_chunked+hybrid_chunked_verified__gpt-6-luna__delimited-omit__r0__b0.25__exploratory` |
| test | delimited / omit | `jev-1.14` + `gpt-6-luna` | `hybrid_jev` | 0.940811 | 0.902052 | 0.955059 | 1.000000 | 0.526692 | n/a | **exploratory** | `test__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-omit__r0__b0.25__s1-jev-1.14__exploratory` |
| test | delimited / omit | `jev-1.14` + `gpt-6-luna` | `hybrid_jev_verified` | 0.929551 | 0.879662 | 0.947472 | 0.992543 | 0.526692 | n/a | **exploratory** | `test__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-omit__r0__b0.25__s1-jev-1.14__exploratory` |
| twins_test | delimited / inline | `jev-1.14` + `gpt-6-luna` | `hybrid_jev` | 0.938033 | 0.895456 | 0.955059 | 1.000000 | 0.516116 | 0.000000 (0/216) | **exploratory** | `twins_test__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-inline__r0__b0.25__s1-jev-1.14__exploratory` |
| twins_test | delimited / inline | `jev-1.14` + `gpt-6-luna` | `hybrid_jev_verified` | 0.928057 | 0.876264 | 0.947446 | 0.992029 | 0.516116 | 0.000000 (0/216) | **exploratory** | `twins_test__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-inline__r0__b0.25__s1-jev-1.14__exploratory` |
| twins_test | delimited / omit | `jev-1.14` + `gpt-6-luna` | `hybrid_jev` | 0.938735 | 0.897077 | 0.955294 | 1.000000 | 0.511349 | 0.000000 (0/216) | **exploratory** | `twins_test__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-omit__r0__b0.25__s1-jev-1.14__exploratory` |
| twins_test | delimited / omit | `jev-1.14` + `gpt-6-luna` | `hybrid_jev_verified` | 0.928507 | 0.877294 | 0.947446 | 0.992029 | 0.511349 | 0.000000 (0/216) | **exploratory** | `twins_test__hybrid_jev+hybrid_jev_verified__gpt-6-luna__delimited-omit__r0__b0.25__s1-jev-1.14__exploratory` |
<!-- generated:end exploratory -->

### Ingestion benchmark

`python-calamine` is faster than this scanner, and the table says by how much. The scanner is
built for a different guarantee: peak memory that stays flat when streaming XML/ZIP padding and
counting up to 10M cells, plus typed hostile-input errors (SPEC §3) instead of crashes or unbounded
reads on zip bombs, DTD entities, CRC lies, and cell or wall-clock overruns.

The two benchmark groups measure distinct workloads: `1x–100x` run full `ingest_package`
(materializing a 294-cell `DocumentIR` across 1x/10x/100x style and empty-row padding), whereas
`100k–10m` run `count_workbook_cells` (streaming scan without holding cell values in RAM). Full
`ingest_package` materialization scales with extracted cell count and is hard-capped by
`IngestionLimits.max_cells` (`1,000,000` by default; ~230 MiB RSS at 100k cells and ~1.5 GiB at 1M
cells).

<!-- generated:begin ingestion-benchmark -->
| Peak RSS, MiB (median) | Mode | Cells | `scanner` | `python-calamine` | `openpyxl-ro` | `openpyxl-ro-reset` | `openpyxl-full` |
|---|---|---|---|---|---|---|---|
| 1x | ingest (`DocumentIR`) | 294 | 35.8 | 16.2 | 38.4 | 37.9 | 39.3 |
| 10x | ingest (`DocumentIR`) | 294 | 36.3 | 16.5 | 39.7 | 38.9 | 65.1 |
| 100x | ingest (`DocumentIR`) | 294 | 37.9 | 20.9 | 53.5 | 53.6 | 348.0 |
| 100k | scan (`count_workbook_cells`) | 100000 | 35.4 | 28.7 | 36.9 | 37.0 | 82.0 |
| 1m | scan (`count_workbook_cells`) | 1000000 | 35.5 | 130.6 | 40.8 | 40.8 | 472.1 |
| 10m | scan (`count_workbook_cells`) | 10000000 | 35.6 | 1153.0 | 80.6 | 80.5 | 3429.4 |

| Work time, ms (median) | Mode | Cells | `scanner` | `python-calamine` | `openpyxl-ro` | `openpyxl-ro-reset` | `openpyxl-full` |
|---|---|---|---|---|---|---|---|
| 1x | ingest (`DocumentIR`) | 294 | 10.8 | 1.6 | 63.1 | 13 | 20 |
| 10x | ingest (`DocumentIR`) | 294 | 76.9 | 11.9 | 463.3 | 98.3 | 161.3 |
| 100x | ingest (`DocumentIR`) | 294 | 727.5 | 115.7 | 4405.5 | 948.9 | 1941.2 |
| 100k | scan (`count_workbook_cells`) | 100000 | 130.2 | 28.6 | 142 | 141.3 | 239.7 |
| 1m | scan (`count_workbook_cells`) | 1000000 | 1332.8 | 295.6 | 1406.9 | 1399.6 | 2733.8 |
| 10m | scan (`count_workbook_cells`) | 10000000 | 13450.9 | 3002.6 | 14650 | 14730.9 | 31597.1 |

Fastest by median work time at every measured scale: `python-calamine`; the scanner ranks 2 of 5. Scanner peak RSS rises 2.0 MiB from 1x to 100x padding (full `ingest_package` into `DocumentIR`) and 0.1 MiB from 100k to 10m value-dense cells (streaming `count_workbook_cells` without materializing cell values).

Measured on Apple M4 Pro, 12 logical CPUs, 24 GiB, arm64, macOS-27.0-arm64-arm-64bit, CPython 3.12.13 at commit `d0a1eb5aa9af`, with 5/7 trials per cell (`reproducible_offline: machine-dependent`; source `evals/results/ingestion-benchmark.json`).
<!-- generated:end ingestion-benchmark -->

## Development

```bash
make check   # every offline gate: lock, ruff, mypy, pytest, boundaries, scans, README drift, results, pre-registration lock
make demo    # the offline demo CI also runs
make report  # re-render the generated README blocks from evals/results
```

## How this was built

This repository was engineered with AI coding agents under human architectural direction, explicit
pre-registered contracts ([`docs/SPEC.md`](docs/SPEC.md), [`docs/decisions/`](docs/decisions/)),
and mechanical CI gates (`make check`). Every published synthetic number is generated from real
runs and offline cassettes, never hand-edited.

## License

MIT — see [`LICENSE`](LICENSE).
