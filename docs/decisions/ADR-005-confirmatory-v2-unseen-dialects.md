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

Recorded on 2026-12-01 UTC (`2026-12-01T03:12:12Z`–`03:25:40Z`, strictly after seal commit `1ef4e9a`
at `03:10:28Z`; `852` unique cassette records / `929` total rows across the three split cassettes for
`gpt-6-luna` and `typesafe/jev-1.14`, `0` HTTP errors, `$1.22` total spend) with
`src/doc_extract_eval/extraction/jev.py` untouched at frozen SHA-256
`a08e2fa230befeefd8ebade6e67fc1c3485e914a17dc120eb15bf04647d10fb1`.
*Auditability disclosure:* at recording time, `V2_SEALED_SPLITS` was excluded from `RunSpec.sealed`,
so this initial live pass did not append to `evals/results/sealed_access_log.jsonl` (see
`evals/failure_analysis.md` §5 for the cassette-timestamp reconciliation). `evals/runner/run.py` and
`evals/runner/lock.py` now include `test_v2` in `RunSpec.sealed` and enforce seal-before-cassettes
git ancestry in `lock check`. Every figure below is reproduced offline from the committed `test_v2`
cassettes in `evals/cassettes/synthetic/` and tracked in `evals/results/test_v2__*.json`.

### 1. Aggregate arm comparison (`test_v2`, 48 packages, dialects I–L)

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

### 2. Pre-registered `H_v2` verdicts & post-hoc per-dialect breakdown (paired cluster bootstrap `B=2000`, Holm-Bonferroni)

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

**Takeaway:** Both pre-registered aggregate hypotheses (`H_v2_1` and `H_v2_2`) are **falsified** on
`test_v2`. The pre-registered arm `hybrid_jev_verified` trailed `llm_only` in F1 on all four unseen
dialects (`-0.85` to `-1.50 pp` on `I–K`, `-8.90 pp` on `L`), while staying non-inferior to
`hybrid_chunked_verified` (`+1.10 pp`, 95% CI `[+0.01, +2.41]`) at `61.4%` of its cost (missing the
`< 60%` upper-bound threshold). In post-hoc per-dialect breakdown (`n = 12` packages per dialect,
unadjusted), `hybrid_jev_verified` cost `20–37%` of `llm_only` on `I`, `J`, and `K` while unseen
decoy dialect `L` (where `Gross Ext = qty * Gross Price != qty * Net Price`) tripped deterministic
arithmetic verification and escalated `L`'s 50–80 row sheets to System-2 (`91.5%` of `llm_only`
cost, `73%` of total `hybrid_jev` spend, `-8.90 pp` F1 vs `llm_only`). Strict post-normalization
verification and System-1 column-mapped row-precision drag also persisted from `E–H`.

## Threats to validity

- **Single-author designer knowledge:** Although `jev.py` was frozen before `test_v2` was generated
  (enforced by SHA-256 and git ancestry in `lock check`), the same author who wrote `jev.py` designed
  dialects `I–L`. That rules out tuning `jev.py` on `test_v2` outputs, but does not rule out
  unconsciously choosing unseen layouts compatible with `jev.py`'s column-role grammar.
- **Small dialect sample (`4` dialects):** Package-cluster bootstrap CIs capture package variance
  within `I–L`, not variance over the space of real-world spreadsheet formats.
- **No `test_v2` injection twins:** `ADR-005` evaluated extraction accuracy and cost on `test_v2`;
  prompt-injection ASR for `hybrid_jev` was measured only exploratorily on `twins_test` (`E–H`).
- **Pre-logger live pass:** Because `V2_SEALED_SPLITS` was not wired into `sealed_access_log.jsonl`
  until after recording, external verification of the live pass rests on git ancestry (`1ef4e9a` ->
  `50c1f07`) and cassette timestamps (`2026-12-01T03:12:12Z`–`03:25:40Z`), not on a pre-run log row.
