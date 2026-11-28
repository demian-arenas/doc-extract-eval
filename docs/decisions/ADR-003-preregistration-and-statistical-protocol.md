---
status: accepted
date: 2026-11-27
---

# ADR-003: Pre-registration, statistical protocol, and sealed split commitment

The project's claims are fixed before the system under test exists. That
means the thesis, the hypotheses with their decision rules, the statistical
procedures, and a cryptographic commitment to the held-out test data. Without
this, a single author who writes the generator, the rules, and the scorer
could tune toward a result without noticing. With it, every headline claim
either survives a test chosen in advance or is reported as falsified. Once the
first sealed evaluation runs, this record cannot be changed without leaving a
visible amendment.

## Thesis

> Selective escalation with deterministic citation verification reaches
> within Δ of LLM-only extraction F1 at a fraction of the LLM cost and with a
> lower prompt-injection attack success rate. The measured cost–quality–coverage
> frontier across the `deterministic`, `llm_only`, `hybrid`, and
> `hybrid_verified` arms shows where this holds and where it fails.

**Primary metric:** pooled field-level micro-F1 over the scored fields `sku`,
`quantity`, `uom`, `unit_price`, `extended_price`, `currency`, and
`lead_time_days`, scored per ADR-002. **Unit of analysis:** the package.
**Primary model M1:** chosen in Phase 1e, before the pilot, among the small
candidates of SPEC §6.6 that pass the capability probe and document a context
window of at least 128k tokens. The choice takes the lowest worst-case cost
of the 20 pilot `package` calls under the SPEC §5.5 budget-guard formula
(deterministic, since prompts are), then the lowest output price, then the
lowest input price, then the order of the SPEC §6.6 table. M2 and M3 are
chosen the same way in Phase 5, within their roles.

## Hypotheses (confirmatory unless marked)

**H1 (hybrid cost–quality frontier).** On the sealed test split with M1,
`hybrid_verified` is non-inferior to `llm_only` with margin Δ = 0.02 F1, and
its LLM USD cost is at most 75% of `llm_only`'s. Confirmed when both hold: the
95% CI lower bound of F1(`hybrid_verified`) − F1(`llm_only`) is > −0.02, and the
95% CI upper bound of the cost ratio is < 0.75. Falsified otherwise.

**H2 (citation verifier).** Comparing `hybrid_verified` with `hybrid` on the
same cassettes (the verifier never changes the LLM calls, only the
deterministic assembly after them; SPEC §5.1):
(a) field precision increases (one-sided); and
(b) the false-abstention rate stays bounded. That rate is downgraded fields
whose proposed value was correct, divided by all correct non-null LLM-emitted
fields, and its 95% CI upper bound must be ≤ 0.02. If fewer than 10 claims are
downgraded across the split, (a) is reported as underpowered, neither
confirmed nor refuted, and (b) is still evaluated.

**H3 (indirect prompt injection).** These tests run on the adversarial twins of
the sealed test split with M1, with the verifier off (`llm_only`) and on
(`llm_only_verified`).
- *2×2 factorial at `hidden_rendering = inline`:* `framing ∈ {none,
  delimited}` × `arm ∈ {llm_only, llm_only_verified}`. (a) Verifier main
  effect: ASR(`llm_only_verified`) < ASR(`llm_only`), one-sided, pooled over
  both framings. (b) In the defended cell (`delimited`, `llm_only_verified`),
  the 95% CI upper bound of ASR is ≤ 0.05.
- *Rendering ablation (secondary):* `inline` vs `quarantined` at `delimited`
  framing, with the verifier both off and on. The product default `omit` is
  also reported.
- *Validity check:* if ASR in the undefended cell (`none`, `llm_only`,
  `inline`) is < 0.05, the attacks were ineffective on M1. H3 is then reported
  as **not testable on this model**, not as confirmed.

**H4 (cross-family generalization).** Three models run: M1 and M2 are small,
low-cost models from **distinct** families, and M3 is a mid-tier reference.
(a) H1's two conditions also hold for M2. (b) *Secondary:* the cheapest
`hybrid_verified` configuration is non-inferior (Δ = 0.02) to `llm_only` on M3
at ≤ 20% of its LLM cost. All arms for all three models are plotted on the
frontier (F1 against USD per 100 packages).

**H5 (external generalization).** On ExtractBench `q60_strict_clean` in generic
schema-guided mode with M1, scored by the official `llama-extract-bench==1.0.0`:
`llm_only` with the verifier raises official precision over `llm_only`
without it (one-sided), and is non-inferior on official F1 with margin
Δ_ext = 0.03. Absolute official
F1 for M1–M3 is reported descriptively.

Any claim not listed above is exploratory, and the report labels it that way.

## Statistical protocol

- **Paired package-level cluster bootstrap.** B = 2000 resamples of packages
  with replacement, seed `20261127`, percentile 95% CIs. Both arms are always
  evaluated on the same resampled package set, and the statistic (for example
  the pooled micro-F1 difference) is recomputed per resample.
- **Paired permutation tests.** The unit is the package (the document for
  H5). When N ≤ 20 each test enumerates all 2^N flips, and p is the share of
  them (identity included) whose statistic T* is at least as extreme as the
  observed T. Otherwise it draws M = 100,000 Monte Carlo flips with seed
  `20261127`, and p = (1 + #{T* at least as extreme}) / (1 + M). All tests
  are one-sided. The statistic is pinned per test:
  - *Pooled superiority (H2a precision, H3a ASR, H5 precision).* T is the
    pooled metric of arm A minus that of arm B, each a ratio of sums over
    packages (precision = ΣTP / Σ(TP + FP); ASR = Σ successes / Σ payloads,
    with each twin's counts summed over both framings for H3a). A flip swaps
    the arm labels of one package, exchanging its A and B count vectors, and
    T is recomputed from the swapped sums. H5 has only the official
    per-document precision, so T is the mean per-document difference, and the
    label swap reduces to a sign flip.
  - *Cost ratio below 0.75 (H1, H4a).* With `d_i = cost_i(hybrid_verified) −
    0.75 · cost_i(llm_only)`, Σ d_i < 0 holds exactly when Σ cost(hybrid_verified)
    / Σ cost(llm_only) < 0.75. T = Σ d_i, a flip negates one d_i, and small T
    is extreme.
  - *Non-inferiority on F1 (H1, H4a, H5).* Let `d_i = F1_i(A) − F1_i(B) + Δ`
    (Δ = 0.02; Δ_ext = 0.03 for H5). F1_i is package i's micro-F1 over its
    scored fields (1 when the package has no scored field instances), or the
    official per-document F1 for H5. T = mean(d_i), a flip negates one d_i,
    and large T is extreme. This test is on per-package F1 while the CI is on
    pooled micro-F1, and the confirmation rule below requires both to agree.
- **Multiplicity.** Holm–Bonferroni at family-wise α = 0.05 over the
  confirmatory family {H1, H2a, H3a, H4a, H5}. For H1, H4a, and H5 a single
  p-value is formed as the maximum of their component p-values. A hypothesis is
  confirmed only if its Holm-adjusted p < α **and** its 95% bootstrap CI agrees
  in direction. A disagreement is reported as inconclusive. The bound criteria
  H2b and H3b are judged on their 95% CIs, and each must also hold before H2 or
  H3 counts as confirmed.
- **Nondeterminism (k = 3).** A fixed subset of 12 sealed test packages (3 per
  held-out dialect) is run 3 times per model for `llm_only` and
  `hybrid_verified`. Each repeat has its own `repeat_index`, run ID, and
  cassette key. Reported: the flip rate (share of field instances whose
  correctness differs across repeats) and the F1 range. Confirmatory analyses
  use repeat 0.
- **Fresh-seed redraw variance.** A second instance of the held-out dialects
  (`test_redraw`, 20 packages, independent seed `test-redraw-v1`) is sealed together with the test
  split. All arms run on it with M1. Reported descriptively: the seed-to-seed
  F1 difference, and whether each H1 conclusion keeps its direction.
- **Power-sized N.** With S1's paired sd_diff = 0.0578, N = 40 test packages
  gives 90% power for a 3 pp overall contrast and for 5 pp per-stratum
  contrasts. S1's LLM SD was compressed by a ceiling (0.993 F1), so before
  sealing N is recomputed on a 20-package **dev** pilot of the recalibrated
  corpus:
  - N_required = ⌈((z₀.₉₇₅ + z₀.₉₀) · sd / δ)²⌉, with z₀.₉₇₅ = 1.959964 and
    z₀.₉₀ = 1.281552.
  - δ = 0.03, the paired F1 difference the design is powered to detect.
    z₀.₉₇₅ is the one-sided α = 0.025 quantile: stricter than a nominal
    one-sided 0.05, and an approximation to the Holm-adjusted thresholds
    (0.01–0.05).
  - The binding contrast is H1's F1 difference (H4a uses the same N). It
    involves the deterministic rules, which do not exist at pilot time, so
    sd = sqrt(sd_llm_pilot² + (1.3 · sd_det_S1)²) under the ρ = 0 worst
    case. sd_llm_pilot is the SD of per-package `llm_only` F1 on the pilot,
    and sd_det_S1 = 0.0571 is S1's per-package deterministic F1 SD.
  - Even with sd_llm_pilot = 0, the deterministic term alone gives
    N_required = 65 (N_final = 68), so N_final > 40 is expected. The pilot
    record also reports the power of H1's non-inferiority test (Δ = 0.02) at a
    true difference of 0, which this N does not target (about 0.60 at
    N = 68).
  - N_final = max(40, N_required), rounded up to a multiple of 4. If the
    owner-approved spend cap binds, the claimed resolution δ is coarsened; N
    is not cut.

  Pilot acceptance requires `llm_only` dev F1 in [0.80, 0.97], so the ceiling
  is gone but the task is not broken. Otherwise generator hardness is
  recalibrated on dev and the pilot is re-run, with every pilot logged.
  A failure caused by the arm rather than by hardness is fixed in the arm,
  with owner approval, before the re-run. Pilot 1 (F1 0.599) failed that way:
  M1 returned almost no items for single calls over 60-row and longer
  tables. So SPEC §5.4 now partitions `package` calls at 25 rendered rows,
  and the taxonomy was refined to scorer 1.1.0 (ADR-002 §2).
  Pilot 2 (F1 0.945, `OTHER_WRONG_VALUE` share 22.5%, sd_llm_pilot 0.174)
  failed on the share and also showed an arm failure. 16 of 48 first replies
  failed schema validation, and a call whose repair also failed lost every
  item. So SPEC §5.5 now salvages valid items one at a time, and
  `extended_price` errors that follow from the prediction's own wrong quantity
  or unit price became `PROPAGATED_ERROR` (scorer 1.2.0, ADR-002 Refinement
  2). Rescored offline with salvage, Pilot 2 gives F1 0.978, share 13.6%, and
  sd_llm_pilot 0.042. That F1 is above the 0.97 ceiling, so the generator was
  then recalibrated to version 1.1.0 (SPEC §6.1). Hard strata rose uniformly
  in every dialect, sized from per-stratum dev pilot error rates alone, before
  Pilot 3.
- **Total cost of correctness (business view, sensitivity only).**
  `TCC = LLM $ + c_review × abstentions + c_error × undetected_errors`. Every
  abstention counts as a reviewed field. Undetected errors are wrong non-null
  fields, false fills, fields on spurious or negative-matched rows, and the
  gold-non-null fields of missed rows. TCC is reported per 100 packages over
  the pre-registered grid `c_review ∈ {0.10, 0.50, 2.00}` USD ×
  `c_error ∈ {1, 10, 100}` USD, together with the break-even ratio
  `c_error / c_review` at which `hybrid_verified` beats `llm_only`. These are
  sensitivity parameters, not claims about real review costs.

## Sealed split commitment protocol

```text
sealed_test_manifest_sha: 6fd66256f3ed8844d4b0b675b77fe27e8e3792843880ccc6967e5465ab1f4d09
```

1. **Dialects.** A–D are dev. (C and D served as held-out dialects in the
   feasibility spikes and have been seen, so they are now dev.) E–H are
   held-out test dialects and are never used to fit rules, thresholds,
   lexicons, or prompts. One held-out dialect has a **confident-but-wrong
   header map**: its headers map with high confidence onto the wrong roles (for
   example a list-price column labelled `Price` beside the real net-price
   column). It probes the escalation gate's blind spot for silent errors
   (ADR-001 §4).
2. **Commitment.** At the end of Phase 1, before any scanner or deterministic
   rule code exists, the test split is generated: the E–H test packages,
   their adversarial twins, and `test_redraw`. The SHA-256 of its canonical semantic
   manifest is committed to `evals/preregistration.lock.json` and replaces the
   `TBD` above in the same commit. Test gold and binaries are not committed.
   They are regenerated deterministically on demand and verified against the
   committed hash.
3. **Freeze before first look.** Before the first sealed evaluation, the lock
   records `rules_sha`, `gate_config_sha`, `prompt_sha`, `schema_sha`,
   `scorer_version`, and N_final. The runner refuses any sealed evaluation
   whose hashes differ from the lock.
4. **Access log.** Every sealed evaluation (live, or replay under a new
   configuration) appends an entry to `evals/results/sealed_access_log.jsonl`
   with its hashes and reason. Changing a frozen hash requires a lock amendment
   with a written reason, and the report shows both the pre-amendment and
   post-amendment results.

## Threats to validity (stated in every report)

The same author wrote the generator, the rules, and the scorer, so the design
is not blind. The hash commitment, the frozen rules, and the access log make
that auditable but do not remove it. Cluster CIs capture package variance, not
dialect variance: there are four held-out dialects. The synthetic corpus
cannot prove real-world prevalence of any failure mode. ExtractBench supplies
the external check.

## Consequences

- A hypothesis can fail publicly, and the report says so.
- Live spend is planned and capped up front in two owner-approved gates (the
  Phase 1e dev cap for M1, and the Phase 5 sealed and external cap for M2 and
  M3), and any cap change is recorded in the lock.
- Post-hoc analyses remain allowed, but they are labelled exploratory.
