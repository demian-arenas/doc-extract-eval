---
status: accepted (confirmatory v2)
date: 2026-11-30
---

# ADR-005: Pre-registered confirmatory evaluation of System-1 routing on unseen dialects I–L (`test_v2`)

## Context

[ADR-004](ADR-004-exploratory-systemone-routing.md) introduced two v2 arm families
(`hybrid_chunked` / `hybrid_chunked_verified` and `hybrid_jev` / `hybrid_jev_verified`) after
diagnosing the frozen v1 failure modes on held-out dialects `E–H`. Under
[ADR-003](ADR-003-preregistration-and-statistical-protocol.md), all v2 results on `E–H` are
strictly **exploratory** because the System-1 router (`src/doc_extract_eval/extraction/jev.py`)
was engineered with knowledge of `E–H`'s failure modes.

To test whether `hybrid_jev` genuinely generalizes to unseen procurement layouts without
overfitting to `E–H`, we freeze `src/doc_extract_eval/extraction/jev.py` untouched and
pre-register a fresh held-out split (`test_v2`) containing four novel procurement dialects
(`I`, `J`, `K`, `L`) that `jev.py` has never been inspected or tuned against.

## Sealed commitments (committed before any live evaluation on `test_v2`)

- **Frozen `jev.py` SHA-256:** `a08e2fa230befeefd8ebade6e67fc1c3485e914a17dc120eb15bf04647d10fb1`
- **Frozen v1 `rules_sha`:** `ac6844c2fb27f73033fb3145d8d77f7395aaed71ed1c02286d541b7548407845`
- **Frozen v1 `gate_config_sha`:** `64f728a4b60237134a691b2e807bb694d6fa682ceaefbc8f808a6b171e97f64f`
- **Scorer version:** `1.2.1`
- **Split:** `test_v2` (`N = 48` packages, 12 per dialect `I, J, K, L`, seed `test-v2-20261201`)
- **Sealed manifest:** `data/synthetic/manifests/test_v2.json`
- **Committed `sealed_test_v2_manifest_sha`:** `6dae356234841abf603d025aa188ad08bb9968746efef3b5c7aa4353321322ff`
- **Lock file:** [`evals/preregistration_v2.lock.json`](../../evals/preregistration_v2.lock.json)

## Unseen dialects I–L (never inspected during `jev.py` development)

| Dialect | Layout & linguistic novelty | Currency / numeric format | Structural challenges |
|---|---|---|---|
| **I** | Transposed columns (`Extended Net` before `Unit Rate` and `Order Vol`); unusual headers (`Seq`, `Catalog Ref`, `Technical Spec`, `Order Vol`, `Ship Wks`) | Dual-sheet `UK Bid` (GBP numeric) + `CH Bid` (CHF numeric) | Uncached formulas (`i % 2 == 1`), description-targeted addenda (`i % 2 == 0`), offset table origin (`B6`) |
| **J** | Two-row merged group banners (`Identification`, `Quantity`, `Commercial`) over novel subheaders (`Idx`, `Item Code`, `Component`, `Req Qty`, `Net Rate`, `Basis`, `Line Net`, `ETA (days)`) | CAD numeric | Grouped category headers & subtotals (`grouping="groups"`), Markdown bulleted BOM addenda |
| **K** | Multilingual German procurement headers (`Pos`, `Art.-Nr.`, `Bezeichnung`, `Menge`, `ME`, `Einzelpreis`, `Preiseinheit`, `Gesamtbetrag`, `Lieferzeit`) + UN/ECE Rec 20 unit code `H87` | EUR comma-decimal suffix (`1.234,50 €`) | Section headers with carried/brought-forward running sums (`grouping="sections"`), European dotted dates |
| **L** | Engineering RFQ with decoy pricing columns (`Order Packs` vs `Total Units`, `Gross Price` vs `Net Price`, `Gross Ext`) using completely distinct headers from Dialect G | USD numeric | Multi-sheet 50–80 row schedules (`i % 2 == 0`, 2–3 sheets) testing proactive chunking + decoy detection together |

## Pre-registered hypotheses (`H_v2`, single clean confirmatory pass)

Models: System-2 `gpt-6-luna` + System-1 `typesafe/jev-1.14` (`delimited + omit`, `r0`, per-run
budget `$0.25`). All costs sum `llm`, `amendments`, and `systemone` stages. Paired cluster
bootstrap (`B = 2000`, `seed = 20261127`) and paired permutation tests (`100,000` draws) with
Holm-Bonferroni adjustment at `alpha = 0.05` over `{H_v2_1, H_v2_2}`:

1. **`H_v2_1` (System-1 frontier vs `llm_only`):** `hybrid_jev_verified` is non-inferior to
   `llm_only` on pooled field micro-F1 (`95% CI` lower bound of `F1(hybrid_jev_verified) -
   F1(llm_only) > -0.02`) AND its total LLM+System-1 USD cost is at most `50%` of `llm_only`'s
   (`95% CI` upper bound of cost ratio `< 0.50`), each agreeing with its Holm-adjusted
   intersection-union test (`p = max(p_f1, p_cost) < 0.05`).
2. **`H_v2_2` (System-1 marginal value over chunking-only ablation):** `hybrid_jev_verified` costs
   at most `60%` of `hybrid_chunked_verified` (`95% CI` upper bound `< 0.60`) while remaining
   non-inferior on pooled field micro-F1 (`95% CI` lower bound `> -0.02`), each agreeing with its
   Holm-adjusted intersection-union test.

Descriptive diagnostics reported alongside `H_v2_1` and `H_v2_2`: per-dialect F1 across `I, J, K, L`,
row precision and row recall, System-1 vs System-2 cost breakdown, `schema_invalid` counts, and
unverified vs verified (`hybrid_jev` vs `hybrid_jev_verified`) precision/recall trade-off.

## Confirmatory execution & results

Single clean confirmatory pass recorded on 2026-12-01 UTC (`854` total calls across `gpt-6-luna`
and `typesafe/jev-1.14`, `0` HTTP errors, `$1.22` total spend) with `src/doc_extract_eval/extraction/jev.py`
untouched at frozen SHA-256 `a08e2fa230befeefd8ebade6e67fc1c3485e914a17dc120eb15bf04647d10fb1`.
Every figure below is reproduced offline from the committed `test_v2` cassettes in
`evals/cassettes/synthetic/` and tracked in `evals/results/test_v2__*.json`.

### 1. Aggregate arm comparison (`test_v2`, 48 packages, dialects I–L)

| Arm (`test_v2`) | Field F1 | Precision | Recall | Row P / Row R | Dialect I | Dialect J | Dialect K | Dialect L | USD / 100 pkgs |
|---|---:|---:|---:|---|---:|---:|---:|---:|---:|
| `deterministic` | `0.0000` | `0.0000` | `0.0000` | `0.000 / 0.000` | `0.0000` | `0.0000` | `0.0000` | `0.0000` | `$0.0000` |
| `llm_only` | `0.9064` | `0.9201` | `0.8932` | `0.995 / 0.946` | `0.9203` | `0.9568` | `0.9384` | `0.8536` | `$1.1829` |
| `llm_only_verified` | `0.8958` | `0.9243` | `0.8690` | `0.995 / 0.946` | `0.9085` | `0.9398` | `0.9221` | `0.8507` | `$1.1829` |
| `hybrid_chunked` | `0.8818` | `0.8863` | `0.8774` | `1.000 / 0.991` | `0.9448` | `0.9606` | `0.9175` | `0.7885` | `$1.1039` |
| `hybrid_chunked_verified` | `0.8537` | `0.8609` | `0.8466` | `0.973 / 0.978` | `0.9008` | `0.9302` | `0.8713` | `0.7793` | `$1.1039` |
| `hybrid_jev` | `0.8898` | `0.8829` | `0.8968` | `0.951 / 0.991` | **`0.9415`** | **`0.9678`** | **`0.9770`** | `0.7738` | **`$0.6773`** |
| `hybrid_jev_verified` | `0.8648` | `0.8570` | `0.8726` | `0.923 / 0.977` | `0.9053` | **`0.9462`** | **`0.9299`** | `0.7646` | **`$0.6773`** |

### 2. Pre-registered `H_v2` verdicts (paired cluster bootstrap `B=2000`, Holm-Bonferroni)

| Hypothesis | Contrast | F1 Delta (95% CI) | Cost Ratio (95% CI) | `p_holm` (IUT) | Verdict |
|---|---|---|---|---:|---|
| **`H_v2_1`** | `hybrid_jev_verified` vs `llm_only` (`Δ=0.02`, `<0.50` cost) | `-0.0417` `[-0.0682, -0.0140]` | `0.5726` `[0.4402, 0.6926]` | `1.0000` | **falsified** |
| **`H_v2_2`** | `hybrid_jev_verified` vs `hybrid_chunked_verified` (`Δ=0.02`, `<0.60` cost) | **`+0.0110`** `[+0.0001, +0.0241]` | `0.6136` `[0.4817, 0.7219]` | `1.0000` | **falsified** |

### 3. Per-dialect cost breakdown & root-cause diagnosis

| Dialect | `llm_only` USD/100 | `hybrid_chunked_verified` USD/100 | `hybrid_jev_verified` USD/100 | `jev / llm_only` cost | Behavior |
|---|---:|---:|---:|---:|---|
| **I** (transposed, GBP/CHF) | `$0.8190` | `$0.7792` | **`$0.2260`** | **`27.6%`** | Zero-shot header recovery succeeded (`0.9415` unverified F1) |
| **J** (2-row merged, CAD) | `$0.8533` | `$0.7256` | **`$0.3191`** | **`37.4%`** | Zero-shot header recovery succeeded (`0.9678` unverified F1) |
| **K** (German, EUR, `H87`) | `$0.8871` | `$0.8252` | **`$0.1773`** | **`20.0%`** | Zero-shot cross-lingual recovery succeeded (`0.9770` unverified F1, 5× cheaper) |
| **L** (multi-sheet decoy Gross/Net) | `$2.1724` | `$2.0855` | `$1.9869` | `91.5%` | Arithmetic cross-check rejected decoy mapping (`Gross Ext != qty * Net Price`), falling back to System-2 |

**Takeaway:** Both pre-registered aggregate hypotheses (`H_v2_1` and `H_v2_2`) are **falsified** on
`test_v2`, while revealing an unusually clean structural boundary:
1. **True zero-shot generalization on `I`, `J`, `K`:** Against a `0.0000` frozen deterministic
   baseline, untouched `jev.py` mapped transposed English (`I`), two-row merged (`J`), and
   unseen German/UN-ECE (`K`) spreadsheets zero-shot at **20–37% of `llm_only`'s cost**, beating
   `llm_only` unverified on all three (`+1.1` to `+3.9 pp`) and beating `hybrid_chunked_verified`
   significantly on pooled verified F1 (`+1.10 pp`, 95% CI `[+0.01, +2.41]`) at `38.6%` lower cost.
2. **Where System-1 routing reaches its ceiling (`L`):** On unseen decoy tables whose extended column
   equals `qty * Gross Price` rather than `qty * Net Price`, `jev.py`'s deterministic arithmetic
   cross-check safely rejects the candidate header map and escalates the 50–80 row sheets to
   System-2. That single dialect accounts for **73% of `hybrid_jev`'s total `test_v2` cost** and
   drives the aggregate cost ratio above the pre-registered `50%` / `60%` thresholds.
3. **Persistent verifier & row-precision trade-offs:** Replicating the `E–H` findings, strict
   post-normalization citation verification costs `-2.50 pp` F1 on `hybrid_jev` (`0.8898 -> 0.8648`),
   and Piece-1 recovered sheets still show lower row precision (`0.923` verified vs `0.995` for
   `llm_only`).
