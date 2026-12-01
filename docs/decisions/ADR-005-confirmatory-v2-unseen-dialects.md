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

<!-- generated:begin v2-confirmatory -->
<!-- generated:end v2-confirmatory -->

### 2. Pre-registered `H_v2` verdicts & post-hoc per-dialect breakdown (paired cluster bootstrap `B=2000`, Holm-Bonferroni)

<!-- generated:begin v2-hypotheses -->
<!-- generated:end v2-hypotheses -->

**Takeaway:** Both pre-registered aggregate hypotheses (`H_v2_1` and `H_v2_2`) are **falsified** on
`test_v2`. In post-hoc per-dialect analysis, untouched `jev.py` generalized zero-shot on transposed
(`I`), two-row merged (`J`), and German/EUR/`H87` (`K`) workbooks against a `0.000` deterministic
baseline (`hybrid_jev_verified` F1 `0.905–0.946` at `20–37%` of `llm_only`'s cost) and remained
non-inferior to `hybrid_chunked_verified` (`+1.10 pp`, 95% CI `[+0.01, +2.41]`) at `38.6%` lower
cost. On unseen decoy dialect `L` (where `Gross Ext = qty * Gross Price != qty * Net Price`),
deterministic arithmetic verification safely rejected the header mapping and escalated `L`'s 50–80
row sheets to System-2 (`91.5%` of `llm_only` cost, `73%` of total `hybrid_jev` spend), pushing
aggregate cost above the pre-registered `50%` / `60%` caps. Strict post-normalization verification
and Piece-1 row-precision drag also persisted from `E–H`.
