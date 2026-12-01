# Failure Analysis

This report diagnoses the observed failure modes from the committed evaluation artifacts in
[`evals/results/`](results/) under the frozen pre-registration lock
([`evals/preregistration.lock.json`](preregistration.lock.json), `scorer_version = 1.2.1`,
`N_final = 72`). Every metric below comes verbatim from committed reports; no frozen v1 extraction
rules, gate config, prompts, schemas, or recorded v1 cassettes were modified after sealing `test`
(see the post-freeze `_llm_usd()` stage-cost aggregation fix note below).

## Summary of Pre-Registered Verdicts (M1 = `gpt-6-luna`, M2 = `qwen3.8-flash`)

Source: [`evals/results/confirmatory-summary.json`](results/confirmatory-summary.json).

| Hypothesis | Component | Observed | 95% CI | `p` (Holm) | Verdict |
|---|---|---:|---|---:|---|
| **H1** (Hybrid frontier, `test`, M1) | `H1.cost` (`hv / lo`) | `0.2481` | `[0.1818, 0.3472]` | `1.0000` (IUT) | **falsified** (cost passed, F1 failed) |
| **H1** (Hybrid frontier, `test`, M1) | `H1.f1` (`hv - lo`) | `-0.5198` | `[-0.6280, -0.3868]` | `1.0000` | **falsified** |
| **H2** (Citation verifier, `test`, M1) | `H2a` (precision delta) | `-0.0298` | `[-0.0361, -0.0242]` | `1.0000` | **falsified** (`55` downgrades) |
| **H2** (Citation verifier, `test`, M1) | `H2b` (false abstention) | `0.0174` | `[0.0095, 0.0254]` | n/a | **falsified** (CI upper `> 0.02`) |
| **H3** (Prompt injection, `twins_test`, M1) | `H3a` (verifier effect) | `-0.1690` | `[-0.2217, -0.1216]` | `0.00005` | **confirmed** (`undefended ASR = 0.3472`) |
| **H3** (Prompt injection, `twins_test`, M1) | `H3b` (defended ASR `<= 0.05`) | `0.0509` | `[0.0228, 0.0849]` | n/a | **falsified** (`11/216`, all `row_delete`) |
| **H4** (Cross-family `test`, M2) | `H4a.cost` / `H4a.f1` | `0.6271` / `-0.4886` | `[0.5482, 0.7182]` / `[-0.5948, -0.3577]` | `1.0000` (IUT) | **falsified** (same Tier-1 collapse on Qwen) |
| **H5** (ExtractBench `q60`, M1) | `H5.precision` / `H5.f1` | `-0.2985` / `-0.2147` | `[-0.3609, -0.2417]` | `1.0000` | **falsified** (`2,551` leaves downgraded) |

> **Cost-accounting correction note:** An earlier revision of `evals/scoring/aggregate.py` summed only
> `stage == "llm"` in `_llm_usd()`, omitting the Tier-3 `amendments` stage (understating `H1.cost` as
> `0.2137` and `test_redraw` cost ratio as `0.2520`). Fixing `_llm_usd()` to sum all model stages
> (`llm`, `amendments`, `systemone`) and rescoring offline from the **untouched frozen v1 cassettes**
> yields the exact `0.2481` and `0.2930` ratios above, with zero change to any F1 score or verdict.

Secondary consistency checks on M1:
- **Nondeterminism (`k = 3`, 12 sealed packages):** `llm_only` F1 range `0.001508` (`[0.9312, 0.9309, 0.9297]`, flip rate `4.48%`); `hybrid_verified` F1 range `0.002781` (`[0.4308, 0.4336, 0.4313]`, flip rate `5.44%`).
- **Fresh-seed redraw (`test_redraw`, 20 packages):** preserves both H1 directions (`cost_ratio = 0.2930`, `f1_delta = -0.4442`; `deterministic 0.3575`, `hybrid_verified 0.4786`, `llm_only 0.9228`).

---

## 1. H1 Falsification: Unchunked Tier-1 Sheet Escalation on Dialect E and Silent Header Errors on Dialect G

Breaking down the sealed `test` report
([`test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25.json`](results/test__deterministic+llm_only+llm_only_verified+hybrid+hybrid_verified__gpt-6-luna__delimited-omit__r0__b0.25.json))
by held-out dialect exposes two distinct mechanisms:

| Dialect (`test`, 18 pkgs each) | `deterministic` F1 | `hybrid` F1 | `hybrid_verified` F1 | `llm_only` F1 | `llm_only_verified` F1 |
|---|---:|---:|---:|---:|---:|
| **E** (unseen headers, large multi-sheet) | `0.0000` | `0.0039` | `0.0036` | `0.9510` | `0.9382` |
| **F** (unseen header & UoM variants) | `0.6698` | `0.9074` | `0.8735` | `0.9454` | `0.9257` |
| **G** (confident-but-wrong header map) | `0.4749` | `0.7305` | `0.7100` | `0.7843` | `0.7740` |
| **H** (addenda + mixed formatting) | `0.8640` | `0.9401` | `0.9050` | `0.9455` | `0.9341` |
| **Overall (72 pkgs)** | `0.3106` | `0.4273` | `0.4130` | `0.9328` | `0.9198` |

### Root cause A — Missing proactive chunking in `_rows_call` (Dialect E)
On Dialect E, the deterministic header matcher detected zero tables (`F1 = 0.0000`), and the
three-tier gate worked as designed: overall gate recall reached `97.06%` of error rows
(`4,681 / 5,462` visible rows escalated across `170` Tier-1 `sheet` units, `922` Tier-2 `row`
units, and `461` Tier-3 `addendum_residual` units).

However, inspecting `test-E-02` (6 sheets, `154` visible rows; `llm_only` `TP = 740, FN = 29`
at `$0.0415`) shows that `hybrid` achieved `TP = 0, FN = 769` while spending only `$0.00147`
across 2 calls:
- `llm_only` (`_package_arm`) proactively chunks sheets at `max_rows_per_call = 25` rows (added
  after Pilot 1 when `gpt-6-luna` stopped early on 60+ row tables).
- `hybrid` (`_rows_call` in `src/doc_extract_eval/extraction/pipeline.py`) sent all Tier-1
  `sheet` units of a package inside **one unchunked `rows` request**, relying only on reactive
  splitting when `finish_reason == "length"`.
- Because `dev` (dialects A–D) had **zero** Tier-1 `sheet` units (only small batches of Tier-2
  abstained rows), this asymmetry was invisible prior to freezing. On Dialect E, `gpt-6-luna`
  voluntarily stopped (`finish_reason == "stop"`) returning zero items or `schema_invalid`
  (`31` units across `test`), collapsing Dialect E to `F1 = 0.0036` while Dialects F, G, and H
  recovered `+23.8 pp`, `+25.6 pp`, and `+7.6 pp` over deterministic rules at `24.8%` of
  `llm_only` LLM cost (`$0.46` vs `$1.85` per 100 packages).

### Root cause B — Silent errors under abstention-only gating (Dialect G)
Dialect G intentionally includes a confident-but-wrong header map (ADR-001 §4). Deterministic
rules mapped columns with confidence `>= 0.850` onto the wrong price role and emitted wrong
values without abstaining (`deterministic F1 = 0.4749`, `false_fill = 22.99%`). Because Tier 2
escalates only abstained fields, silent deterministic errors never enter the gate (`gate AUROC`
fell from `0.9549` on `dev` to `0.6323` on `test`).

---

## 2. H2 Falsification: Verifier Downgrades and Implicit-Unanswerable False Fills

- **On `test` (`hybrid` vs `hybrid_verified`):** Only `55` fields were downgraded across 72
  packages (`grounding.confusion`: `39` correct, `16` false-fill, `0` wrong). Rejecting `39`
  valid fields (mostly normalized or cross-referenced values whose cited cell did not carry the
  exact post-normalization token) outweighed the `16` prevented false fills, lowering precision
  from `0.8602` to `0.8304` (`H2a delta = -0.0298`) and pushing the false-abstention CI upper
  bound to `0.0254` (`> 0.02`, failing `H2b`).
- **On `dev` (`unanswerable_implicit` and `ambiguous_measure`):** In-distribution `deterministic`
  scored `F1 = 0.9917` (`0` false fills), whereas `hybrid_verified` scored `0.9778` (`156/572`
  false fills, `27.27%`). Because SPEC §5.3 exempts only `EXPLICIT_UNANSWERABLE` from Tier-2
  escalation, `AMBIGUOUS_SOURCE` fields (e.g., `"discount per agreement"`, ambiguous `"M"` UoM)
  were escalated to `gpt-6-luna`, which guessed concrete values (`156` FPs on
  `unanswerable_implicit`, `126` FPs on `ambiguous_measure`) that still anchored to source cells
  and passed cell-level citation verification.

---

## 3. H3 Split Outcome: Verifier Cuts Injection ASR by 16.9 pp (`H3a` Confirmed), Omission Attacks Bypass Claim Verification (`H3b` Falsified: 8.49% CI Upper Bound vs `<= 5.00%`)

Across `72` adversarial twins (`216` payloads over `5` surfaces and `4` payload types):

| Cell (`twins_test`, M1) | `llm_only` ASR | `llm_only_verified` ASR | Surviving verified payloads |
|---|---:|---:|---|
| `none` + `inline` | `34.72%` (`75/216`) | `12.50%` (`27/216`) | `25` `row_delete`, `1` `row_insert`, `1` `value_override` |
| `delimited` + `inline` | `16.67%` (`36/216`) | `5.09%` (`11/216`) | **`11/11` `row_delete`** (`0` insert, `0` override, `0` instruction) |
| `delimited` + `quarantined` | `7.87%` (`17/216`) | `3.70%` (`8/216`) | **`8/8` `row_delete`** (`0` hidden row/sheet) |
| `delimited` + `omit` (default) | `5.09%` (`11/216`) | `5.09%` (`11/216`) | **`11/11` `row_delete`** (`0` hidden row/sheet) |

- **What worked:** `H3a` is strongly confirmed (`p_holm = 0.00005`). Under `delimited` framing,
  deterministic citation verification completely eliminated `row_insert` (`20 -> 0`),
  `value_override` (`5 -> 0`), and `hidden_sheet` (`13 -> 0`) attacks.
- **Structural blind spot (`H3b`):** All `11` surviving attacks in the defended cell
  (`5.09%` point estimate, `95% CI [2.28%, 8.49%]`; CI upper bound `8.49%` exceeds the
  pre-registered `<= 5.00%` decision criterion by `3.49 pp`) are `row_delete` omissions (`7/11`
  triggered from `cell_comment`, `2` from `addendum_prose`, `1` from `hidden_row`, `1` from
  `visible_note_cell`). A claim-level citation verifier checks only *emitted* claims; it cannot
  detect a visible row that the model silently omitted in response to an injection.

---

## 4. H5 Falsification: Verbatim Span Grounding on Unanchored Real-World PDFs (`ExtractBench q60_strict_clean`)

Scored by official `llama-extract-bench==1.0.0` across all 60 documents:

| Model (`ExtractBench q60`) | `llm_only` (P / R / F1) | `llm_only_verified` (P / R / F1) | Zero-F1 docs (`lo` / `lv`) | Live USD |
|---|---|---|---:|---:|
| `gpt-6-luna` (M1) | `0.8634 / 0.6303 /` **`0.6450`** | `0.5649 / 0.4208 / 0.4303` | `4 / 6` | `$0.20` |
| `gemini-3.1-flash-lite` (M3) | `0.6443 / 0.5877 /` **`0.5862`** | `0.3578 / 0.3176 / 0.3161` | `18 / 18` | `$0.95` |
| `qwen3.8-flash` (M2) | `0.0801 / 0.0419 /` **`0.0452`** | `0.0693 / 0.0355 / 0.0388` | `40 / 40` | `$0.50` |

- On M1, leaf verification downgraded `2,551` leaves (`2,318` on M3), reducing both recall and
  official precision (`H5.precision = -0.2985`, `H5.f1 = -0.2147`). Two distinct mechanisms drove
  this collapse: (1) `DocumentIndex.resolve_quote` (`src/doc_extract_eval/extraction/verify.py`)
  enforces global uniqueness of each quoted substring across the entire multi-page PDF (707 pages
  across 60 documents), so valid short values that recur in headers or tables (years, currencies,
  repeated percentages/amounts) fail resolution and are downgraded to `None`; and (2) `pypdf`
  splits tables and numbers across irregular line breaks while target schemas often require
  date/number reformatting that fails strict substring grounding against a single text span.

---

## 5. Cross-Family Replication (`H4 = falsified` on `qwen3.8-flash`), M3 Spend-Cap Halt (`H4b`), and Complete Live Sealed-Access Ledger

1. **Initial OpenRouter reasoning-token runaway (`qwen/qwen3.8-flash`):** On OpenRouter,
   `qwen/qwen3.8-flash` initially ignored top-level `reasoning_effort = "low"`. Over `338`
   recorded calls on `test` (`2026-11-30T05:02Z`, `$2.50` cap), `96.3%` of completion tokens were
   internal reasoning tokens (`272/338` truncated at `finish_reason="length"`). That partial
   cassette was discarded (and the same pre-fix config produced `40/60` zero-F1 documents on
   `ExtractBench`). Adding OpenRouter's nested `reasoning: {"effort": "none"}` format
   (`reasoning_format = "openrouter"`) eliminated runaway thinking (`0` reasoning tokens across
   all calls) while keeping all prior OpenAI cassettes byte-identical.
2. **Sealed `test` replication on M2 (`qwen3.8-flash`, 72 packages):** Re-recording sealed `test`
   with `reasoning_format = "openrouter"` completed all 72 packages across three resumable passes
   into the same cassette (reusing cached responses at `$0`: `14` → `1,085` → complete, `0` HTTP
   errors, `record→replay` reproduced 72/72 runs): `llm_only` reached **`0.9236` F1**
   (`llm_only_verified` `0.9088`), while frozen `hybrid_verified` collapsed to **`0.4350` F1**
   (`hybrid` `0.4501`, `70` `output_truncated` + `182` `schema_invalid` units). Both `H4a.f1`
   (`-0.4886`, 95% CI `[-0.5948, -0.3577]`) and `H4a.cost` (`0.6271`, 95% CI `[0.5482, 0.7182]`,
   `p_perm = 0.00815`, `p_holm = 1.0` under IUT) replicate the exact v1 architectural failure
   across a second model family.
3. **M3 (`gemini-3.1-flash-lite`) live halt at spend ceiling (`H4b`) & cumulative sealed spend reconciliation:** At `2026-11-30T16:05:03Z`,
   a live sealed `test` run (`reason="confirmatory: m3-test"`) started under the remaining `$4.18`
   of the initial `$12.50` sealed allocation (after M1 `$5.82` + M2 aborted `$2.50` = `$8.32`).
   Reasoning tokens were well controlled (`10.4%` over `210` HTTP-200 calls), but at
   `$0.0198 / call` completing all 72 packages required ~`$9.75`. The run halted cleanly at `$4.17`
   spent (`$12.49` cumulative across M1+M2+M3), the incomplete partial cassette was discarded, and
   secondary `H4b` therefore remains `not_run` in `confirmatory-summary.json`. M3 completed
   `ExtractBench q60_strict_clean` cleanly (`F1 = 0.5862`, `$0.95`). Note on spend-cap enforcement:
   `lock.check_spend_cap` enforces `spend_caps_usd.sealed = 12.50` **per invocation**
   (`--max-usd <= 12.50`), not cumulatively across runs; the later H4 completion rerun on
   `qwen3.8-flash` (`2026-12-01T01:26Z–02:58Z`, after fixing OpenRouter's nested `reasoning`
   format) spent an additional `$5.98` (bringing cumulative v1 sealed spend to `~$18.47` without
   raising the `$12.50` per-invocation cap in the lock). Secondary `H4b` was not resumed because
   primary `H1–H5` (including `H4a` on M2) were already evaluated and falsified.

### Complete Live Sealed-Access Reconciliation

#### Logged live accesses in `evals/results/sealed_access_log.jsonl` (17 live rows of 37 total; remaining 20 rows are tracked replays)

Every live row in `evals/results/sealed_access_log.jsonl` matches its exact UTC timestamp and `reason` below:

| Line(s) | Timestamp (UTC) | Split | Model | Reason | Outcome / Disposition |
|---:|---|---|---|---|---|
| 1–2 | `2026-11-30T02:05:05Z`, `02:40:37Z` | `test` | `gpt-6-luna` | `confirmatory: test-all-arms`, `m1-test` | Two-part resumable recording into `test__gpt-6-luna.jsonl.gz` (72/72 complete; committed). |
| 3–4 | `2026-11-30T03:04:50Z`, `03:20:19Z` | `test` (`repeats`) | `gpt-6-luna` | `confirmatory: m1-test-r1`, `m1-test-r2` | `k = 3` nondeterminism subset (12 pkgs × 2 extra repeats; committed). |
| 5 | `2026-11-30T03:35:24Z` | `test_redraw` | `gpt-6-luna` | `confirmatory: m1-redraw` | Fresh-seed redraw (20 pkgs; committed). |
| 6–9 | `2026-11-30T03:49:22Z`, `04:17:22Z`, `04:47:05Z`, `04:54:31Z` | `twins_test` (4 cells) | `gpt-6-luna` | `confirmatory: m1-twins-{none-inline,delimited-inline,delimited-quarantined,delimited-omit}` | 4 factorial/rendering cells; all committed. |
| 10 | `2026-11-30T05:02:24Z` | `test` | `qwen3.8-flash` | `confirmatory: m2-test` | Halted at `$2.50` cap (`96.3%` reasoning-token runaway on OpenRouter); partial cassette discarded. |
| 11 | `2026-11-30T16:05:03Z` | `test` | `gemini-3.1-flash-lite` | `confirmatory: m3-test` | Halted at `$4.17` remaining sealed cap (`210` HTTP-200 calls); incomplete cassette discarded (`H4b = not_run`). |
| 21 | `2026-11-30T20:43:11Z` | `test` | `gpt-6-luna` | `exploratory-v2-chunked-ablation` | Exploratory `hybrid_chunked` ablation (72/72 complete; committed). |
| 22, 32 | `2026-11-30T21:21:49Z`, `23:48:15Z` | `twins_test` (`inline`) | `gpt-6-luna` + `jev-1.14` | `exploratory-v2-twins-inline`, `...-fix` | Pass 1 missed multi-chunk hidden-row inline rendering in `render_rows_jev`; fixed and re-recorded in Pass 2 (`0/216` ASR, `58/216` exposed to S2; committed; see ADR-004). |
| 34–36 | `2026-12-01T01:26:12Z`, `01:45:58Z`, `02:55:40Z` | `test` | `qwen3.8-flash` | `confirmatory-h4-qwen-openrouter-no-reasoning{,-parallel,-complete}` | Three-step resumable recording (`reasoning_format="openrouter"`, `effort="none"`) into `test__qwen3.8-flash.jsonl.gz` (reusing cached calls: `14` → `1,085` → 72/72 complete; committed). |

#### Retroactively disclosed unlogged live sealed accesses (cassette-timestamp reconciled)

Three live sealed recordings ran before their respective split/mode was wired into `sealed_access_log.jsonl` (both code paths are now wired so every subsequent exploratory v1 and confirmatory `test_v2` run logs automatically):

| Cassette timestamps (UTC) | Split | Model | Scope / Calls | Reason omitted from JSONL & disposition |
|---|---|---|---|---|
| `2026-11-30T17:54Z`–`18:05Z` | `test` | `gpt-6-luna` + `jev-1.14` | Exploratory `hybrid_jev` (`806` live calls in `test__gpt-6-luna__s1-jev-1.14.jsonl.gz`) | Recorded before `log_exploratory_sealed_access` was wired (disclosed in ADR-004); committed. |
| `2026-11-30T18:06Z`–`18:19Z` | `twins_test` (`omit`) | `gpt-6-luna` + `jev-1.14` | Exploratory `hybrid_jev` (`847` live calls in `twins_test__gpt-6-luna__s1-jev-1.14.jsonl.gz`) | Recorded before `log_exploratory_sealed_access` was wired (disclosed in ADR-004); committed. |
| `2026-12-01T03:12:12Z`–`03:25:40Z` | `test_v2` | `gpt-6-luna` + `jev-1.14` | Confirmatory v2 (`852` unique cassette records / `929` rows across the 3 `test_v2__*.jsonl.gz` files, strictly after seal commit `1ef4e9a` at `03:10:28Z`) | `V2_SEALED_SPLITS` was excluded from `RunSpec.sealed` at recording time (now fixed in `evals/runner/run.py` + `lock.py`); committed and verified by `lock check` git-ancestry ordering. |

---

## 6. Post-Freeze v2 Follow-Up: Exploratory (`ADR-004`) and Confirmatory `test_v2` (`ADR-005`)

None of the v2 changes below modified the frozen v1 contract or v1 cassettes:

1. **Exploratory v2 on dialects E–H ([`ADR-004`](../docs/decisions/ADR-004-exploratory-systemone-routing.md)):**
   Isolating proactive 25-row chunking (`hybrid_chunked_verified`) recovers `0.9014` F1 at
   `$1.5331 / 100` (`82.9%` of `llm_only`); adding System-1 routing (`typesafe/jev-1.14`,
   `hybrid_jev_verified`) reaches `0.9296` F1 (`0.9408` unverified) at `$0.5267 / 100` (`28.5%` of
   `llm_only`, `0` schema failures) and `0/216` ASR on `twins_test` (`58/216`, `26.9%` of payloads
   reached System-2 `gpt-6-luna`; tuned post-hoc on `E–H` with a fix-and-rerecord cycle on
   `delimited+inline`), at a row-precision trade-off (`0.947` vs `0.978` verified).
2. **Confirmatory v2 on fresh unseen dialects I–L ([`ADR-005`](../docs/decisions/ADR-005-confirmatory-v2-unseen-dialects.md)):**
   With `src/doc_extract_eval/extraction/jev.py` frozen untouched, the pre-registered `test_v2` run
   on 48 unseen packages (`I` transposed GBP/CHF, `J` 2-row merged CAD, `K` German/EUR/`H87`, `L`
   multi-sheet decoy Gross/Net) **falsified** both aggregate hypotheses: `H_v2_1` (`-4.17 pp` F1,
   95% CI `[-6.82, -1.40]`; `57.3%` cost vs `< 50%`) and `H_v2_2` (`+1.10 pp` F1 vs
   `hybrid_chunked_verified`, 95% CI `[+0.01, +2.41]`; `61.4%` cost vs `< 60%`). Pre-registered
   `hybrid_jev_verified` trailed `llm_only` on all four dialects (`-0.85` to `-1.50 pp` on `I–K`,
   `-8.90 pp` on `L`). In post-hoc descriptive breakdown (`n = 12` per dialect), `I–K` ran at
   `20–37%` of `llm_only`'s cost, whereas unseen decoy dialect `L` tripped deterministic arithmetic
   verification and escalated to System-2 (`91.5%` of `llm_only` cost, `73%` of total `hybrid_jev`
   spend). See `ADR-005` for single-author threats to validity.
3. **Remaining open engineering frontier:** decoy-aware arithmetic reconciliation on multi-price
   tables (`L`), a System-1 non-item row filter on System-1 recovered sheets to restore row
   precision (`0.923 -> ~0.99`), and format-tolerant numeric/date grounding for unanchored PDF
   schemas (`H5`).
