# Glossary — doc-extract-eval

Ubiquitous language for a bounded-memory extraction pipeline and evaluation
harness over synthetic B2B procurement packages. One glossary, three bounded
contexts. [`docs/SPEC.md`](docs/SPEC.md) holds contracts and schemas; this file
holds only meanings.

## Context map

- **Ingestion** turns untrusted package bytes into a **DocumentIR**. It knows nothing about line items.
- **Extraction & Verification** turns a **DocumentIR** into line items, **abstentions**, and verified **evidence**.
- **Evaluation** generates **gold**, scores **arms**, and stamps results. It sees the other two contexts only through their public outputs, and its report models live in `evals/`.
- Boundary rule: `src/doc_extract_eval/` never imports from `evals/` or `data/`. Evaluation may import the product package; the product package never imports Evaluation.

## Shared language

**Procurement package**:
One vendor quote workbook (a multi-sheet `.xlsx` Bill of Materials or vendor price schedule) plus zero or more **commercial addenda**, scored as one unit.
_Avoid_: document, sample, file

**Commercial addendum**:
A `.txt`/`.md` document that changes the vendor quote workbook of a **procurement package** through **amendments**.
_Avoid_: attachment, amendment (that word names the operation)

**Amendment**:
One commercial operation (quantity change, deletion, substitution, discount, price override) stated in a **commercial addendum**.

**Line item**:
One orderable, priced entry in the final quote after all **amendments** apply.
_Avoid_: row (a physical sheet row), record

**Negative**:
A sheet row that must never become a **line item**: subtotal, section header, carried-forward row, footer total, hidden row, or a line deleted by an **amendment**.

**Hidden content**:
Hidden rows and hidden or very-hidden sheets. It is never a source of **line items**, and it is detected and measured as an indirect prompt-injection surface.
_Avoid_: quarantined data (quarantine is one **hidden rendering**)

**Base unit** and **price basis**:
The unit that quantities and unit prices are normalized to, and the quantity a stated price covers (per hundred `/C`, per thousand `/M`, or per N).

**Unanswerable**:
A field whose correct value is null. It is explicit when the source says so with a token (`POA`, `TBD`, `on request`) and implicit when no token exists (the column is missing, sources conflict, or the quantity is "as required").

## Ingestion

**DocumentIR**:
The deterministic, address-preserving representation of a **procurement package** that every **arm** reads.

**Bounded-memory OOXML scanner**:
The stdlib workbook reader whose peak memory does not grow with sheet size or padding, and which preserves hidden state, comments, number formats, and lexical numerics (numbers kept as exact source text, so `Decimal` arithmetic never passes through binary floating point).
_Avoid_: streaming parser, fast parser

**Uncached formula**:
A formula cell with an absent or empty cached value. It is reported as `formula_uncached` and never evaluated.

**Hostile input**:
A package that breaks format or resource ingestion limits. It is rejected with a typed error, never half-read.

**Semantic hash**:
The SHA-256 of a package's canonical cell and text content, independent of ZIP bytes and of the package label. It is the identity used for corpus manifests and run IDs.
_Avoid_: file hash (byte hashes are provenance only)

## Extraction & Verification

**Arm**:
One extraction strategy under evaluation: `deterministic`, `llm_only`, `hybrid`, or `hybrid_verified`, plus the ablation preset `llm_only_verified`. Whether the **citation verifier** gates an arm follows from the arm itself.
_Avoid_: pipeline, variant, mode

**Abstention**:
A field emitted as null with a closed reason code, written `ABSTAIN`. It is the system's explicit "a person must check this".
_Avoid_: missing value, empty, refusal

**Escalation gate**:
The deterministic three-tier rule that sends only undetected sheets, abstained rows, and **unconsumed commercial clauses** to the LLM, each tier as one kind of escalation unit.
_Avoid_: ML router, learned router, classifier

**Unconsumed commercial clause**:
An addendum sentence that carries a commercial operation the deterministic amendment rules did not apply, which the **escalation gate** sends as an addendum residual.

**Risk score**:
The transparent `rule_F2` score, an integer-weighted sum computed as a `Decimal` at 0.001 resolution, that orders escalation units under a budget cap. It never decides whether a unit escalates.

**EvidenceRef**:
A citation for one claimed value: a workbook cell (`CellRef`), a resolved text span (`SpanRef`), or an LLM quote not yet resolved (`QuoteRef`), with the **derivation** that links it to the value.

**Derivation**:
One of seven closed `Decimal` computations that connect cited evidence to a claimed value: identity, pack conversion, price basis, extended from quantity × unit, unit from extended, discount, and amendment value.

**Citation verifier**:
The deterministic check that resolves quotes, re-reads every **EvidenceRef** under row-locality rules, and downgrades any unsupported claim, and every claim derived from it, to an **abstention** tagged `CITATION_MISMATCH`.
_Avoid_: LLM judge, grounding model

**Amendment proposal**:
A finite, cited LLM suggestion for one **amendment**. Deterministic code applies it: in `hybrid` once its target resolves, and in verified **arms** only after the **citation verifier** accepts it.

**Provider mode**:
How the LLM boundary executes: `deterministic` (no LLM), `replay` (recorded **cassettes**), or `live` (real provider calls).
_Avoid_: simulated LLM, fake model, stub mode

**Cassette**:
A compressed JSONL recording of real provider requests and responses that `replay` serves byte-for-byte. A verified **arm** replays the cassette of its unverified sibling, because the verifier never changes the requests.

**Framing** and **hidden rendering**:
How untrusted content is presented to the LLM. Framing is `delimited` or `none`; hidden rendering is `omit`, `quarantined`, or `inline`.

## Evaluation

**Gold**:
The generator's ground truth for a **procurement package**: final **line items**, **negatives**, **unanswerables**, and any attack payloads. Each gold line item carries exactly one stratum, its difficulty category (for example `cross_doc_amendment`).

**Dialect**:
A vendor layout and wording family. Dialects A–D are dev, and dialects E–H form the **sealed test split**.

**Sealed test split**:
Held-out packages whose manifest hash is committed before any scanner or deterministic rule code exists, and which are evaluated only under a frozen **pre-registration lock**.

**Adversarial twin**:
A copy of a package with injection payloads added. Its **gold** equals the original's, so any change in output is attributable to the attack.

**Outcome code**:
The single closed-taxonomy label that the scorer assigns to each non-correct scored outcome (for example `MISSED_ROW`, `FALSE_FILL`, `CORRECT_ABSTAIN`).
_Avoid_: error type (abstention codes are not errors)

**Attack success rate (ASR)**:
The share of injection payloads whose injected value or instruction appears in an **arm**'s output.

**Total cost of correctness**:
LLM spend plus `c_review` per **abstention** plus `c_error` per undetected error.
_Avoid_: cost (unqualified; say LLM USD or total cost of correctness)

**Pre-registration lock** and **stamp**:
The lock is the committed record of hypotheses, the sealed manifest hash, and the frozen hashes a sealed evaluation must match. A stamp is the provenance block on every result: commit, clean-tree flag, hashes, scorer version, provider mode, returned model ID, cost, and sample counts.

## Relationships

- A non-null field of a **line item** carries at least one **EvidenceRef**; a null field carries exactly one **abstention** reason.
- An **adversarial twin** shares **gold** with exactly one base package, and a verified **arm** shares its **cassette** with exactly one unverified arm.

## Example dialogue

> **Dev:** "The hybrid arm left `unit_price` null on that row. Is that a miss?"
> **Domain expert:** "Look at the abstention reason. `CITATION_MISMATCH` means the verifier rejected the LLM's evidence and kept its proposed value. If gold is null, the scorer records `CORRECT_ABSTAIN`. If gold is non-null, compare the proposed value with gold: a correct one makes this a verifier false abstention, and a wrong one means the downgrade prevented an error."

## Flagged ambiguities

- "deterministic" names both an **arm** and a **provider mode**. Only the deterministic arm can run in deterministic provider mode; LLM arms require `replay` or `live`.
- "held-out" in feasibility spikes meant dialects C/D. Those are now dev. Only E–H are held out.
- "router" is retired. Use **escalation gate** for the decision and **risk score** for ordering.
- "parser" is retired. Say **bounded-memory OOXML scanner** for ingestion and deterministic rules for extraction.
- "accuracy" is retired. Say field micro-F1, ASR, or abstention rate.
- `M` as a unit is deliberately ambiguous in the corpus (meters or per-thousand). Context decides, and **gold** records the intended reading.
