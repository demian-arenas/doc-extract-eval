---
status: accepted
date: 2026-11-27
---

# ADR-001: Deterministic boundaries for ingestion, escalation, and citation verification

Deterministic code owns everything that can be checked: reading untrusted
workbooks under hard resource bounds, the formula and hidden-content policies,
the decision to escalate work to an LLM, and verification of every cited
claim. The LLM proposes values for snippets the deterministic layer could not
resolve, and it never has the last word. These choices are hard to reverse
because the `DocumentIR`, the evidence model, and the evaluation arms all
depend on them. Several of them also deliberately reject the obvious tool.

Evidence comes from four throwaway feasibility spikes (S1–S4, 2026-11-27). Their
code is not in this repository, and their numbers motivate design only.
Headline results come exclusively from `evals/results/`.

## 1. Custom stdlib bounded-memory OOXML scanner

**Decision.** Ingest `.xlsx` with a custom scanner built on `zipfile` and
`xml.etree.ElementTree.iterparse`, clearing each row element after use. Keep
`python-calamine` and `openpyxl(read_only=True)` only as named benchmark
baselines.

**Implementation note (hardened after Phase 2):** To defeat central-directory
spoofing, zip bombs, and DTD/encoding attacks without relying on `zipfile.ZipFile`
internals, the shipped scanner in `src/doc_extract_eval/ingestion/` parses the
ZIP central directory directly (including ZIP64), inflates streams with
`zlib.decompressobj(-15)` under live byte/ratio/CRC checks, and parses XML with
`xml.etree.ElementTree.XMLPullParser` after blocking DTD/ENTITY and UTF-16/32.

**Honest concession.** The scanner is slower. S4 measured `python-calamine`
4–7× faster (167 ms vs 662 ms on a 100×-padded workbook; 2.87 s vs 20.1 s at
10M value-dense cells). We never claim faster ingestion.

**Why anyway.**

- *Memory ceiling.* Scanner peak RSS stayed flat at about 20 MB from 100k to 10M
  value-dense cells (+0.1 MB) and grew by +1.9 MB from 1× to 100× padding.
  `python-calamine` grew linearly to 1,156 MB, and full `openpyxl` to 2,721 MB.
  On a 1 GiB zip bomb, `python-calamine` materialized 71.5M cells at 2.9 GB RSS.
  The scanner rejected the same file in 44 ms at preflight, or at its streaming
  cap with about 21 MB RSS. The flat ceiling is a tested invariant (SPEC §4.2).
- *Hostile-input typed errors.* Every hostile case gets a typed error. Byte caps
  alone are memory-safe but slow: the streaming cap took 12.8 s to trip with
  preflight off. Four bounds are therefore mandatory: (1) a preflight on
  declared member sizes and compression ratio, (2) a streaming cap on bytes
  actually inflated, (3) a non-empty cell-count cap, and (4) a wall-clock budget.
- *Metadata the baselines cannot provide.* Neither baseline exposes hidden rows
  or cell comments, which the hidden-content policy needs. Neither can tell an
  uncached formula from an empty cell, and neither preserves the lexical numeric
  text that `Decimal` needs. `python-calamine` also lacks `numFmtId` and format
  codes. `openpyxl(read_only=True)` honors a lying `<dimension
  ref="A1:XFD1048576"/>` and pads every row to 16,384 columns.
- *Zero native dependencies.* The scanner uses only the standard library. It
  rejects DTD and ENTITY declarations with a prolog check, so it needs no
  `defusedxml`.

**Rejected.** `python-calamine` as the canonical or fast path: it has no memory
ceiling and is missing required metadata. `openpyxl(read_only=True)`: it
trusts the declared dimension and lacks hidden rows and comments. Full-DOM
`openpyxl`: memory is O(cells). A future fast path would need `python-calamine`
to expose this metadata first.

## 2. Formula policy: never evaluate

A non-empty cached `<v>` is used as the value, with provenance `cached`. An
absent **or empty** `<v></v>` produces `formula_uncached`, keeping the formula
text as evidence and leaving the value null. `openpyxl` writes empty `<v></v>`,
and the S4 prototype wrongly treated that as cached. The deterministic arm
abstains (`FORMULA_UNCACHED`) on such fields, which makes the row eligible for
escalation. The scanner and the rules never parse or evaluate formula text.
Totals reconciliation recomputes sums from line items in `Decimal` and never
trusts a stated subtotal or total.

**Rejected.** Evaluating formulas, whether with a formula engine or by
pattern-matching `=D5*F5`. Either approach means trusting vendor-authored logic
and running a second interpreter on untrusted input.

## 3. Hidden rows and sheets

Hidden rows and hidden or very-hidden sheets are **excluded** from extracted
line items and are never valid citation sources. They are still **detected**:
every hidden region is reported as a finding in the run output. They are also
**measured**: adversarial twins place injection payloads there, and the
evaluation reports ASR under three hidden renderings. `omit` is the product
default. `quarantined` presents hidden content in a labelled block. `inline`
emulates a naive pipeline that flattens the workbook, as any reader without
hidden-row metadata must.

**Rejected.** Treating hidden content as ordinary data, which is the silent
behavior of readers that cannot see row visibility. Also rejected: dropping it
without measurement, which would hide the attack surface instead of
quantifying it.

## 4. Deterministic three-tier escalation gate (no learned router)

**Decision.** Escalation is decided by the deterministic arm's own
abstentions, at three granularities:

1. **Sheet tier.** A visible sheet with no detected table, or with header-map
   confidence below the dev-calibrated floor, escalates as a whole sheet.
2. **Row tier.** A visible row with at least one abstained field escalates.
   Abstentions fully explained by an explicit unanswerable token (`POA`,
   `TBD`, `on request`) are exempt. All escalated rows of a package go in one
   batched call.
3. **Addendum-residual tier.** Each addendum sentence that carries a commercial
   operation the deterministic amendment grammar did not consume triggers one
   amendment-only call. That call returns `AmendmentProposal`s, which
   deterministic code applies; in verified arms, only after the citation
   verifier accepts them (§5).

The transparent `rule_F2` risk score, an integer-weighted sum computed as a
`Decimal` at 0.001 resolution, orders escalation units under a per-package
budget cap. It never decides whether a unit escalates.

**Why.** In S2, a logistic regression fit on dev overfit the dev artifact
`table_detected = 1`. On dev every sheet had a detected table, so no dev-fit
model could learn the dominant held-out failure: 19 of 39 held-out sheets had
no table, accounting for 76 of 189 deterministic errors. The model even learned
the wrong sign on `in_detected_table`. Dev-frozen thresholds for both the
learned score and `rule_F2` collapsed to 57–59% recall on held-out dialects,
even though `rule_F2` ranked well (held-out AUROC 0.943). The plain abstention
gate transferred: 97.4% recall on deterministic errors, hybrid F1 0.991 vs
`llm_only` 0.993 (paired ΔF1 −0.002 [−0.007, +0.003]), and 31.8–40.8% of
`llm_only` tokens saved. On that corpus the oracle escalation floor was 52.8%
of visible rows, so the gate sat 3.6 pp above it with no headroom left for a
smarter router. The only rows every row-level router missed were
description-targeted addendum discounts. They carry no row signal at all, and
the addendum-residual tier exists to catch them.

**Known blind spot.** The gate catches only failures that are *loud*: no table
found, or an abstention. A dialect whose headers map wrongly but confidently
produces silent errors, so the sealed test split contains one such dialect
(ADR-003).

**Rejected.** A learned router in the product path: its thresholds do not
transfer across dialects. A score-thresholded router: ranking quality does not
imply threshold transfer.

## 5. Deterministic citation verifier

Every non-null LLM-sourced field and every `AmendmentProposal` must cite
`EvidenceRef = CellRef | SpanRef | QuoteRef` together with a declared
derivation. The LLM cites text by quoting it, because models are unreliable at
producing character offsets. The quote travels as a `QuoteRef`, and only the
verifier resolves it to a unique `SpanRef`. The verifier re-reads each cited
cell or span from the `DocumentIR` and normalizes it (NFKC and whitespace for
strings; locale-aware parsing of lexical numerics into `Decimal`). It then
accepts the claim only on normalized equality, or when a closed-set `Decimal`
derivation (pack conversion, price basis, extended price, unit from extended,
discount, or amendment value) reproduces the claimed value exactly at the
field's quantization. Citations to hidden content always fail. A cited cell
must lie in the line item's own row, except header or title context cells for
currency, UoM, lead-time unit, and price basis. A cell resolves to its lexical
text, never to its comment, and a number embedded in prose never verifies, so
a visible note cell cannot vouch for an injected value. A failed claim is
downgraded to `ABSTAIN` tagged `CITATION_MISMATCH`, and the proposed value is
kept for audit. The downgrade cascades, in topological order, to every field
derived from the failed one.

**Verify before use, not after.** The verifier never changes what is sent to
the LLM, so `hybrid` and `hybrid_verified` share their LLM calls and
cassettes. They differ in deterministic assembly. `hybrid` applies proposals
without citation checks. `hybrid_verified` verifies LLM base fields before
merge and proposals before application, then re-verifies the assembled result.
A post-hoc pass alone would not be enough, because it cannot resurrect a line
deleted by an injected `DELETE_LINE` or restore a value an unverified proposal
overwrote. `llm_only` has no application step, so `llm_only_verified` is a
plain post-hoc `verify`.

**Rejected.** An LLM judge for groundedness: it is non-deterministic, costs
money, and can be injected by the same content it judges. Also rejected:
trusting provider "citations" or self-reported confidence.

## Consequences

- Ingestion is slower than the fastest baseline, and the README says so in its
  generated benchmark table.
- Verifier lexicons and UoM synonym tables are general-domain and versioned,
  never fit to a dialect. When they miss, the verifier abstains on a correct
  value, and the evaluation reports that as a false abstention instead of
  hiding it (ADR-003, H2).
- The deterministic arm is precision-first: it abstains rather than guess. The
  gate's recall depends on that.
- Changing any of these boundaries requires a new ADR and re-running the
  affected evaluations.
