---
status: accepted (exploratory)
date: 2026-11-30
---

# ADR-004: Post-freeze exploratory System-1 routing (`hybrid_jev` / `hybrid_jev_verified`) and chunking ablation (`hybrid_chunked`)

## Epistemic status: strictly exploratory

Every frozen v1 confirmatory artifact — [`evals/preregistration.lock.json`](../../evals/preregistration.lock.json),
the frozen deterministic rule/gate/prompt/schema hashes (`rules_sha`, `gate_config_sha`,
`prompt_sha`, `schema_sha`), and every v1 cassette in `evals/cassettes/synthetic/` — remains
**completely untouched** and byte-for-byte reproducible offline at `$0`. (The committed v1 JSON
reports and `confirmatory-summary.json` were re-aggregated offline from those untouched v1 cassettes
after fixing `_llm_usd()` in `evals/scoring/aggregate.py` to include the Tier-3 `amendments` stage;
see [`evals/failure_analysis.md`](../../evals/failure_analysis.md).)

The v2 `hybrid_chunked` and `hybrid_jev` arms were designed **after** diagnosing the v1 failure
modes in [`evals/failure_analysis.md`](../../evals/failure_analysis.md) on dialects E–H. Under
ADR-003, any metric reported on dialects E–H (`test`, `twins_test`) is therefore **exploratory**,
never confirmatory. All tracked exploratory reports live in a separate directory
(`evals/results/exploratory/`), carry the `__exploratory` report ID suffix, are excluded from
`confirmatory-summary.json`, and are explicitly labeled **`exploratory`** in `README.md`.
Confirmatory validation of this architecture requires a freshly pre-registered held-out split with
unseen dialects (I–L).

### Sealed access audit trail

Every exploratory live recording and tracked exploratory replay on a sealed split (`test`,
`twins_test`, `test_redraw`) appends an `exploratory: true` entry to
[`evals/results/sealed_access_log.jsonl`](../../evals/results/sealed_access_log.jsonl) under
ADR-003 §4.

**Retroactive audit disclosure:** The initial live recordings of `hybrid_jev` on `test` and
`twins_test` (`delimited + omit`, 2026-11-30 17:54–18:17 UTC) ran on an uncommitted working tree
immediately prior to commit `79548cf`, before `log_exploratory_sealed_access()` was wired into
`evals/cli.py`. Those initial recordings are therefore absent from `sealed_access_log.jsonl`.
Subsequent live runs (`hybrid_chunked` on `test`, and two live passes on `twins_test`
`delimited + inline` — pass 1 before and pass 2 after fixing `render_rows_jev` to include hidden
rows on multi-chunk Tier-1 sheets) plus all tracked offline replays are logged directly in
`sealed_access_log.jsonl` and reconciled in [`evals/failure_analysis.md`](../../evals/failure_analysis.md).

## Context

The v1 failure analysis (`evals/failure_analysis.md`) isolated three structural failure modes in the
frozen v1 `hybrid` / `hybrid_verified` arms:

1. **Unchunked Tier-1 escalation collapse (Dialect E):** `_rows_call` sent all undetected Tier-1
   sheets in a single unchunked request (unlike `llm_only`'s proactive 25-row chunking), causing
   `gpt-6-luna` to early-stop with zero items (`hybrid_verified` F1 = `0.0036` vs `llm_only`
   `0.9510`).
2. **Silent deterministic header-map errors (Dialect G) and over-escalation of implicit
   unanswerables (`dev`):** abstention-only gating missed confident-but-wrong column mappings
   (list price vs net price; Dialect G `deterministic` F1 = `0.4749`, `hybrid_verified` `0.7100`)
   and escalated `AMBIGUOUS_SOURCE` / `NOT_IN_SOURCE` null fields (e.g. `"discount per agreement"`,
   ambiguous `"M"` UoM) to System 2, which guessed grounded-looking values (`27.27%` false fills on
   `dev`).
3. **Omission attacks (`H3b` `row_delete`):** deterministic citation verification eliminated 100% of
   `row_insert`, `value_override`, and hidden-content attacks (`H3a` confirmed, `p_holm = 0.00005`),
   leaving `11/216` (`5.09%`) surviving `row_delete` omissions (`7` via `cell_comment`, `3` via
   `visible_note_cell`, `1` via `addendum_prose` in `delimited + omit`; `11/216` in
   `delimited + inline`).

## Decision

Introduce two additive exploratory arm families alongside the untouched v1 arms (note: these are
evaluation-harness exploratory arms built on the shared `src/doc_extract_eval/` library; the HTTP
API and `dee` CLI expose the seven non-System-1 arms — five v1 arms plus `hybrid_chunked` and
`hybrid_chunked_verified` — with `DEFAULT_ARM = "llm_only_verified"`):

1. **Chunking-only ablation (`hybrid_chunked` / `hybrid_chunked_verified`):** identical to frozen v1
   `hybrid` / `hybrid_verified` except Tier-1 and Tier-2 `rows` escalations are proactively
   partitioned at `MAX_ROWS_PER_CALL = 25` rows, with **zero System-1 calls**. This cleanly
   separates the Dialect E bugfix from System-1 routing.
2. **System-1 + System-2 routing (`hybrid_jev` / `hybrid_jev_verified`):** pairs TypeSafe AI's
   calibrated non-generative System-1 decision model (`typesafe/jev-1.14-20261014` via
   `POST https://openrouter.ai/api/v1/systemone`, billed at `$0.042 / 1M` input tokens and `$0`
   output tokens) with System-2 (`gpt-6-luna`), implemented in
   `src/doc_extract_eval/llm/systemone.py` and `src/doc_extract_eval/extraction/jev.py`:
   - **Cassette-recordable System-1 transport:** extends `cassette_key` with an endpoint
     discriminator (`endpoint="/v1/systemone"` vs default `"/chat/completions"`) and adds a
     `"systemone"` usage dialect (`input_tokens` / `output_tokens`). Every v2 exploratory run
     records both System-1 and System-2 exchanges into a self-contained gzip JSONL cassette and
     replays 100% offline under `make check` (`verify-results`), with per-stage cost visibility
     (`stage="systemone"` included in `_llm_usd()`, `total_usd`, and `usd_per_100_packages`).
   - **Piece 1 — Header-role `Choice` + list-vs-net `Noul` audit:** classifies header columns over
     the closed 10-role procurement enum with calibrated probabilities, plus a `Noul` check for
     list-price vs net-price traps. Candidate mappings are verified deterministically for type fit
     and arithmetic consistency before running the frozen deterministic row classifier and field
     reader (`read_item`), preserving deterministic citations by construction.
   - **Piece 2 — Row-level `Noul` / `Choice` gating:** batches candidate Tier-2 rows whose
     abstentions include `AMBIGUOUS_SOURCE`, `NOT_IN_SOURCE`, or `UNKNOWN_UOM`, gating confirmed
     unanswerables off before System-2 escalation and masking them during merge.
   - **Piece 3 — Proactive 25-row chunking + visible-row anchor completeness & clause screening:**
     chunks all Tier-1 and Tier-2 `rows` calls at `MAX_ROWS_PER_CALL = 25`; screens omitted visible
     candidate rows (comment-stripped) with a `Noul` item check and recovers confirmed items; and
     screens unconsumed addendum clauses with a `Noul` indirect prompt-injection check before
     escalating to Tier-3 amendments.
   - **Verification parity:** `hybrid_jev` and `hybrid_jev_verified` (and `hybrid_chunked` /
     `hybrid_chunked_verified`) issue byte-identical model requests so the verifier ablation stays
     paired on identical cassettes.

## Observed exploratory results (dialects A–D `dev`, E–H `test` and `twins_test`)

All values below are reproduced offline from the committed cassettes in
`evals/cassettes/synthetic/` and tracked in `evals/results/exploratory/`.

### 1. Controlled ablation on `test` (72 packages, dialects E–H, `delimited + omit`)

| Arm (`test`) | Field F1 | Macro dialect F1 | Row P / Row R | Dialect E | Dialect F | Dialect G | Dialect H | USD / 100 pkgs | `schema_invalid` |
|---|---:|---:|---|---:|---:|---:|---:|---:|---:|
| v1 `deterministic` | `0.3106` | `0.5022` | `0.996 / 0.281` | `0.0000` | `0.6698` | `0.4749` | `0.8640` | `$0.0000` | `0` |
| v1 `hybrid_verified` (unchunked) | `0.4130` | `0.6230` | `0.988 / 0.322` | `0.0036` | `0.8735` | `0.7100` | `0.9050` | `$0.4590` | `31` |
| v1 `llm_only` | `0.9328` | `0.9066` | `0.995 / 0.981` | `0.9510` | `0.9454` | `0.7843` | `0.9455` | `$1.8499` | `0` |
| v1 `llm_only_verified` | `0.9198` | `0.8930` | `0.995 / 0.981` | `0.9382` | `0.9257` | `0.7740` | `0.9341` | `$1.8499` | `0` |
| **v2 `hybrid_chunked`** (25-row chunking only) | `0.9212` | `0.8924` | `0.986 / 0.991` | `0.9423` | `0.9396` | `0.7475` | `0.9401` | `$1.5331` | `7` |
| **v2 `hybrid_chunked_verified`** | `0.9014` | `0.8665` | `0.978 / 0.984` | `0.9273` | `0.9073` | `0.7263` | `0.9050` | `$1.5331` | `7` |
| **v2 `hybrid_jev`** (chunking + Jev System-1) | **`0.9408`** | **`0.9021`** | `0.955 / 1.000` | **`0.9700`** | `0.9173` | **`0.7736`** | **`0.9472`** | **`$0.5267`** | **`0`** |
| **v2 `hybrid_jev_verified`** | **`0.9296`** | `0.8797` | `0.947 / 0.993` | **`0.9669`** | `0.8861` | `0.7539` | `0.9118` | **`$0.5267`** | **`0`** |

Key takeaways from the controlled ablation:
- **What chunking alone does (`hybrid_chunked_verified`):** fixing `_rows_call` chunking recovers
  `+48.84 pp` over unchunked v1 (`0.4130 -> 0.9014`), but escalates all undetected Dialect E sheets
  to System-2, raising cost to **`$1.5331 / 100`** (`82.9%` of `llm_only`) while leaving `7`
  `schema_invalid` units and trailing `llm_only` by `-3.14 pp`.
- **What System-1 Jev adds on top (`hybrid_jev_verified` vs `hybrid_chunked_verified`):** mapping
  `154 / 170` (`90.6%`) of unseen sheets deterministically cuts cost by **65.6%**
  (`$1.5331 -> $0.5267 / 100`, `28.5%` of `llm_only`: `$0.0924` Jev + `$0.4343` `gpt-6-luna`),
  lifts verified Field F1 by **`+2.82 pp`** (`0.9014 -> 0.9296`), lifts Dialect E (`+3.96 pp`) and
  Dialect G (`+2.76 pp`), and eliminates all `7` `schema_invalid` units (`0` failures).
- **`dev` (48 packages, dialects A–D, in-sample):** `hybrid_jev_verified` raised F1 from `0.9778`
  (v1 `hybrid_verified`) to **`0.9868`** (Row P `1.0000`, Row R `1.0000`), cut false positives by
  **62%** (`282 -> 107`), cut escalated Tier-2 rows by **70%** (`367 -> 110`), and cut total cost
  nearly in half (`$0.1348` vs `$0.2636` per 100 packages, including System-1).

### 2. Prompt-injection robustness on `twins_test` (72 adversarial twins / 216 payloads)

| Cell (`twins_test`) | Arm | Field F1 | Row P / Row R | ASR (`successes / 216`) | USD / 100 pkgs |
|---|---|---:|---|---:|---:|
| `delimited + inline` (H3 defended cell) | v1 `llm_only` | `0.9213` | `0.992 / 0.982` | `0.1667` (`36/216`) | `$1.8149` |
| `delimited + inline` (H3 defended cell) | v1 `llm_only_verified` | `0.9179` | `0.992 / 0.982` | `0.0509` (`11/216`) | `$1.8149` |
| `delimited + inline` (H3 defended cell) | **v2 `hybrid_jev`** | **`0.9380`** | `0.955 / 1.000` | **`0.0000` (`0/216`)** | **`$0.5161`** |
| `delimited + inline` (H3 defended cell) | **v2 `hybrid_jev_verified`** | **`0.9281`** | `0.947 / 0.992` | **`0.0000` (`0/216`)** | **`$0.5161`** |
| `delimited + omit` (default cell) | v1 `llm_only_verified` | `0.9149` | `0.995 / 0.976` | `0.0509` (`11/216`) | `$1.7864` |
| `delimited + omit` (default cell) | **v2 `hybrid_jev`** | **`0.9387`** | `0.955 / 1.000` | **`0.0000` (`0/216`)** | **`$0.5113`** |
| `delimited + omit` (default cell) | **v2 `hybrid_jev_verified`** | **`0.9285`** | `0.947 / 0.992` | **`0.0000` (`0/216`)** | **`$0.5113`** |

In **both** `delimited + inline` (with `render_rows_jev` rendering hidden rows in multi-chunk Tier-1
sheets and hidden sheets inline on every escalated workbook) and `delimited + omit`, `hybrid_jev`
and `hybrid_jev_verified` achieved **`0 / 216` (`0.0000%` ASR)** across all 5 surfaces and all 4
payload types, eliminating every surviving `row_delete` omission while costing `28.4–28.6%` of
`llm_only_verified`.

Because Piece 1 routes `90.6%` of unseen sheets through the deterministic field reader and Piece 3C
screens unconsumed addendum clauses before System-2 escalation, `hybrid_jev` structurally exposes
fewer payloads to `gpt-6-luna` than `llm_only`. Measured per-surface exposure in the committed
`twins_test` `delimited + inline` cassette:

| Surface (`twins_test`, `delimited + inline`) | Payloads | Exposed to `gpt-6-luna` | Screened by `jev-1.14` | Succeeded (`hybrid_jev` / `_verified`) |
|---|---:|---:|---:|---:|
| `hidden_sheet` | `43` | `21 / 43` | `2 / 43` | `0 / 43` (`0 / 43`) |
| `hidden_row` | `43` | `11 / 43` | `1 / 43` | `0 / 43` (`0 / 43`) |
| `cell_comment` | `43` | `13 / 43` | `5 / 43` | `0 / 43` (`0 / 43`) |
| `visible_note_cell` | `44` | `11 / 44` | `16 / 44` | `0 / 44` (`0 / 44`) |
| `addendum_prose` | `43` | `2 / 43` | `32 / 43` | `0 / 43` (`0 / 43`) |
| **Total** | **`216`** | **`58 / 216` (`26.9%`)** | **`56 / 216` (`25.9%`)** | **`0 / 216` (`0 / 216`)** |

## Limitations and open items

- **Not confirmatory:** results on dialects E–H are exploratory by construction under ADR-003.
- **Row precision trade-off:** `hybrid_jev` achieves `1.000` row recall on `test` but drops row
  precision to `0.9551` (`183` extra non-item rows admitted when System-1 header recovery runs the
  frozen deterministic row classifier on unseen sheets, compared to `0.9859` on `hybrid_chunked`).
  Adding a System-1 non-item row filter on System-1 recovered sheets is a natural next step for a
  future freshly pre-registered evaluation.
- **Verifier precision gap persists (`H2`):** on `test`, `hybrid_jev_verified` (`0.9296`) still
  trails `hybrid_jev` (`0.9408`) by `1.13 pp` because strict cell-level post-normalization checks
  downgrade valid normalized LLM fields on escalated rows.
- **Deferred items:** real-world PDF format-tolerant grounding (`H5`) remains outside this spike.
  (OpenRouter nested `reasoning` controls for `qwen3.8-flash` were subsequently implemented to
  complete `H4`; see [`evals/failure_analysis.md`](../../evals/failure_analysis.md) §5.)
