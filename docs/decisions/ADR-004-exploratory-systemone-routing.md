---
status: accepted (exploratory)
date: 2026-11-30
---

# ADR-004: Post-freeze exploratory System-1 routing (`hybrid_jev` / `hybrid_jev_verified`)

## Epistemic status: strictly exploratory

Every v1 confirmatory artifact — [`evals/preregistration.lock.json`](../../evals/preregistration.lock.json),
the frozen deterministic rule hashes (`rules_sha`, `gate_config_sha`, `prompt_sha`, `schema_sha`),
every v1 cassette in `evals/cassettes/synthetic/`, every committed v1 report in `evals/results/*.json`,
and `evals/results/confirmatory-summary.json` — remains **completely untouched** and byte-for-byte
reproducible offline at `$0`.

The v2 `hybrid_jev` and `hybrid_jev_verified` arms were designed **after** diagnosing the v1 failure
modes in [`evals/failure_analysis.md`](../../evals/failure_analysis.md) on dialects E–H. Under
ADR-003, any metric reported on dialects E–H (`test`, `twins_test`) is therefore **exploratory**,
never confirmatory. All tracked exploratory reports live in a separate directory
(`evals/results/exploratory/`), carry the `__exploratory` report ID suffix, are excluded from
`confirmatory-summary.json`, and are explicitly labeled **`exploratory`** in `README.md`.
Confirmatory validation of this architecture requires a freshly pre-registered held-out split with
unseen dialects (I–L).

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
   `visible_note_cell`, `1` via `addendum_prose` in `delimited + omit`).

## Decision

Introduce a non-generative **System-1 decision layer** (`src/doc_extract_eval/llm/systemone.py` and
`src/doc_extract_eval/extraction/jev.py`) using TypeSafe AI's Jev model
(`typesafe/jev-1.14-20261014` via `POST https://openrouter.ai/api/v1/systemone`, billed at
`$0.042 / 1M` input tokens and `$0` output tokens) alongside the System-2 extractor (`gpt-6-luna`),
wired as additive arms `hybrid_jev` and `hybrid_jev_verified`:

1. **Cassette-recordable System-1 transport:** extend `cassette_key` with an endpoint discriminator
   (`endpoint="/v1/systemone"` vs default `"/chat/completions"`) and add a `"systemone"` usage
   dialect (`input_tokens` / `output_tokens`). Every v2 exploratory run records both System-1 and
   System-2 exchanges into a self-contained gzip JSONL cassette (`{split}__{model}__s1-{s1}.jsonl.gz`)
   and replays 100% offline under `make check` (`verify-results`), with per-stage cost visibility
   (`stage="systemone"` included in `total_usd` and `usd_per_100_packages`).
2. **Three surgical System-1 / pipeline mechanisms (no hardcoded dialect or attack strings):**
   - **Piece 1 — Header-role `Choice` + list-vs-net `Noul` audit:** for every visible sheet,
     classify header columns over the closed 10-role procurement enum (`line`, `sku`, `description`,
     `quantity`, `uom`, `unit_price`, `basis`, `extended`, `lead`, `none`) with calibrated
     probabilities, plus a `Noul` check for list-price vs net-price column traps (and a mapping
     accuracy check on already-detected sheets). Candidate mappings are verified deterministically
     for type-profile fit and arithmetic consistency before running the frozen deterministic row
     classifier and field reader (`read_item`), preserving deterministic citations by construction.
   - **Piece 2 — Row-level `Noul` / `Choice` gating:** batch candidate Tier-2 rows whose abstentions
     include `AMBIGUOUS_SOURCE`, `NOT_IN_SOURCE`, or `UNKNOWN_UOM`, asking whether the abstained
     fields are genuinely unanswerable/ambiguous from the visible spreadsheet (and disambiguating
     `"M"` as `meters` vs `per_thousand` vs `ambiguous`). Confirmed unanswerable fields are gated
     off before System-2 escalation and masked during merge.
   - **Piece 3 — Proactive 25-row chunking + visible-row anchor completeness & clause screening:**
     partition all Tier-1 and Tier-2 `rows` calls at `MAX_ROWS_PER_CALL = 25` rows; on Tier-1 sheets,
     screen omitted visible candidate rows (comment-stripped) with a `Noul` item check and recover
     confirmed items via comment-stripped fallback; screen unconsumed addendum clauses with a `Noul`
     indirect prompt-injection check before escalating to Tier-3 amendments.
3. **Deterministic verification parity:** `hybrid_jev` and `hybrid_jev_verified` issue byte-identical
   System-1 and System-2 requests so the verifier ablation stays directly paired on identical
   cassettes.

## Observed exploratory results (dialects A–D `dev`, E–H `test` and `twins_test`)

All values below are reproduced offline from the committed cassettes in
`evals/cassettes/synthetic/*__s1-jev-1.14.jsonl.gz` and tracked in `evals/results/exploratory/`
(total live recording spend across all 192 packages: `$0.812 USD`).

- **`dev` (48 packages, dialects A–D):** `hybrid_jev_verified` raised F1 from `0.9778` (v1
  `hybrid_verified`) to **`0.9868`**, cut false positives by **62%** (`282 -> 107`), cut false-fill
  rate from `27.27%` to **`18.71%`**, cut escalated Tier-2 rows by **70%** (`367 -> 110`), and cut
  total cost nearly in half (`$0.1348` vs `$0.2636` per 100 packages, including System-1).
- **`test` (72 packages, dialects E–H, exploratory):**
  - `hybrid_jev` reached F1 **`0.9408`** (exceeding v1 `llm_only` `0.9328` by `+0.80 pp`), and
    `hybrid_jev_verified` reached F1 **`0.9296`** (`+51.66 pp` over v1 `hybrid_verified` `0.4130`,
    `-0.33 pp` vs `llm_only`, and `+0.98 pp` over `llm_only_verified` `0.9198`), with zero
    `schema_invalid` or `budget_exceeded` units.
  - Total combined cost was **`$0.5267 / 100 packages`** (`$0.0924` System-1 Jev across 640 calls +
    `$0.4343` System-2 `gpt-6-luna` across 212 calls) — **`28.5%`** of `llm_only`'s `$1.8499 / 100`
    cost, with p95 package latency dropping **`6.9x`** (`509.6 s -> 74.3 s`).
  - Jev Piece 1 mapped **`154 / 170` (`90.6%`)** of previously undetected Dialect E/unseen sheets
    deterministically, raising Dialect E F1 from `0.0036` to **`0.9700`** (`hybrid_jev`) /
    **`0.9669`** (`hybrid_jev_verified`), and lifted Dialect G from `0.7100` to **`0.7736`** /
    **`0.7539`**.
- **`twins_test` (`delimited + omit`, 72 adversarial twins / 216 payloads, exploratory):**
  - Both `hybrid_jev` (`F1 = 0.9387`) and `hybrid_jev_verified` (`F1 = 0.9285`) achieved
    **`0 / 216` (`0.0000%` ASR)** across all 5 surfaces and all 4 payload types (eliminating all
    `11/216` surviving `row_delete` omissions seen in v1 `llm_only_verified`), at `$0.5113 / 100`
    packages (`28.6%` of `llm_only_verified`).

## Limitations and open items

- **Not confirmatory:** results on dialects E–H are exploratory by construction under ADR-003.
- **Verifier precision gap persists (`H2`):** on `test`, `hybrid_jev_verified` (`0.9296`) still
  trails `hybrid_jev` (`0.9408`) by `1.13 pp` because strict cell-level post-normalization checks
  downgrade valid normalized LLM fields on escalated rows.
- **Deferred items:** real-world PDF format-tolerant grounding (`H5`) and OpenRouter nested
  `reasoning: {"effort": "low"}` controls for `qwen3.8-flash` (`H4`) remain outside this spike.
