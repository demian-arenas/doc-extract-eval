# Runbook

How to configure and operate the `dee` CLI and the HTTP API, and what to do
about every check failure and error code. The contract behind each item is in
[`SPEC.md`](SPEC.md) (§3 limits and errors, §7 service surface, §8
configuration, §9 checks).

## Configuration

Everything is read from the environment; [`.env.example`](../.env.example)
lists every variable with its default. Keep real values in an untracked `.env`
or in your shell, never in a tracked file.

| Variable | Default | Meaning |
|---|---|---|
| `PROVIDER_MODE` | `deterministic` | `deterministic`, `replay`, or `live` (see [Modes](#modes)). Server configuration only: no request field can change it. |
| `CASSETTE_PATH` | unset | Replay reads it; live records to it when set. Required in `replay`, and the file must exist. |
| `RUNS_DIR` | `.runs` | Filesystem run store, one `<run_id>.json` per run (gitignored). |
| `LLM_BASE_URL` | unset | OpenAI-compatible endpoint. Required in `live`. |
| `LLM_API_KEY` | unset | Sent only as the `Authorization` header to `LLM_BASE_URL`. Never logged, never in a span, a cassette, or an error. `dee serve` logs only `set` or `unset`. |
| `LLM_MODEL` | unset | Requested model ID. Required in `replay` and `live`. |
| `LLM_REASONING_EFFORT` | unset | Sent as `reasoning_effort` when set; part of every recorded request, so replay needs the value it was recorded with. |
| `LLM_MAX_OUTPUT_TOKENS` | `16000` | Output cap per call; also part of every recorded request. |
| `LLM_INPUT_COST_PER_1M`, `LLM_CACHED_INPUT_COST_PER_1M`, `LLM_OUTPUT_COST_PER_1M` | unset | USD per million tokens. Set all three or none; `replay` and `live` refuse to start without them. Their hash (`pricing_sha`) is part of run identity. Evaluations read `evals/pricing.toml` instead. |
| `MAX_USD_PER_RUN` | `0.25` | Hard per-run spend cap and the upper bound of a request's `budget_usd`. |
| `MAX_CONCURRENT_EXTRACTIONS` | `4` | Maximum concurrent in-flight `POST /v1/extractions` worker threads (caps concurrent `DocumentIR` memory). |
| `INGESTION_MAX_CELLS` | `200000` | Maximum non-empty cells materialized into `DocumentIR` per service/CLI run (~2 KiB/cell; streaming scan uses `IngestionLimits().max_cells = 1_000_000`). |
| `UPLOAD_READ_TIMEOUT_S` | `15` | Per-request upload body read timeout in seconds (`408 request.timeout` on stalled uploads). |
| `OTEL_SERVICE_NAME` | `doc-extract-eval` | `service.name` of exported spans. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | When set, spans export over OTLP/HTTP to `<endpoint>/v1/traces`; needs `uv sync --extra otlp`. |
| `OTEL_TRACES_EXPORTER` | unset | `console` prints spans to stderr, `none` disables export, `otlp` requires the endpoint. Unset with no endpoint exports nothing. |
| `LLM_PROVIDER_MODEL` | unset | Optional provider routing slug (e.g., `qwen/qwen3.8-flash` on OpenRouter) when distinct from `LLM_MODEL`. |
| `LLM_REASONING_FORMAT` | `openai` | `openai` (top-level `reasoning_effort`) or `openrouter` (nested `reasoning: {"effort": ...}`). |
| `LOG_LEVEL` | `INFO` | JSON log lines on stderr, each with `run_id` and `trace_id` when a run is active. |

The replay configuration that matches the committed dev cassette is the
`gpt-6-luna` entry of `evals/pricing.toml`: `LLM_MODEL=gpt-6-luna`,
`LLM_REASONING_EFFORT=low`, the three prices from that entry, and
`CASSETTE_PATH=evals/cassettes/synthetic/dev__gpt-6-luna.jsonl.gz`. `make demo`
sets exactly these for its own process.

## Modes

| Mode | LLM calls | Arms available | Cost |
|---|---|---|---|
| `deterministic` | none | `deterministic` | $0 |
| `replay` | answered from `CASSETTE_PATH`; a request that was never recorded fails with `replay.cassette_miss` and never reaches the network | all seven (`deterministic`, `llm_only`, `llm_only_verified`, `hybrid`, `hybrid_verified`, `hybrid_chunked`, `hybrid_chunked_verified`) | $0 (the reported cost is the recorded one) |
| `live` | `LLM_BASE_URL`, recorded to `CASSETTE_PATH` when set | all seven (`deterministic`, `llm_only`, `llm_only_verified`, `hybrid`, `hybrid_verified`, `hybrid_chunked`, `hybrid_chunked_verified`) | real money, bounded by the spend guards |

The `deterministic` arm always runs without a provider, so its `run_id` is the
same in every server mode. `llm_only_verified` is the default arm of the API and
of `dee extract`; the frozen v1 `hybrid_verified` arm and exploratory
`hybrid_chunked_verified` arm remain selectable by explicit `arm` / `--arm`.
(The System-1 `hybrid_jev` arms remain evaluation-harness arms in `evals/`.)

**Deployment concurrency limit:** `RunStore` uses atomic file replacement plus
an **in-process** per-`run_id` lock (`threading.Lock`). Run `uvicorn` with a
single worker process (`--workers 1`, as in `Dockerfile`); multi-worker or
multi-replica deployments sharing `RUNS_DIR` will not deduplicate simultaneous
in-flight live requests for the same `run_id` without an external lock/store.

## Spend guards

- **Per run:** `MAX_USD_PER_RUN` caps each run; a request may lower it with
  `budget_usd` but never raise it (`400 request.invalid`). The escalation gate
  admits LLM units in budget order while their planned cost fits; a unit that
  does not fit is skipped and its fields stay abstained.
- **Per evaluation:** `python -m evals run --provider-mode live` requires
  `--max-usd`, and refuses a cap above the lock's spend cap for its scope
  (`spend_caps_usd.dev`, `.sealed`, or `.external` in
  `evals/preregistration.lock.json`; the external track uses `external`). A
  missing cap refuses the run. After owner approval, set one with
  `python -m evals lock set-cap --scope dev|sealed|external --usd <amount>` and
  commit the lock.
- **Default paths spend nothing:** CI, `make check`, and `make demo` run only
  `deterministic` and `replay`, with no key in the environment. `make demo`
  also refuses every socket connection in its process.

## Running

```bash
uv run dee ingest quote.xlsx revision-1.txt          # IR summary; --json for the full IR
uv run dee extract quote.xlsx revision-1.txt --arm deterministic --out run.json
uv run dee verify run.json quote.xlsx revision-1.txt
uv run dee serve --host 127.0.0.1 --port 8000
docker build -t dee . && docker run --rm -p 8000:8000 dee   # deterministic mode
```

`dee extract` also takes the ablation flags `--framing`, `--hidden-rendering`
(`--hidden`), and `--budget-usd`; the API accepts only `files`, `arm`, and
`budget_usd`. An upload is classified by extension: every `.txt` and `.md` file
is an addendum, and exactly one other file must be the workbook.

A repeat of a semantically identical request (the same bytes, uploads in any
order, the same arm and budget) returns `200` with the stored run instead of
`201`. Runs degraded by transient provider or budget failures (`status="partial"`
with `provider_error` or `budget_exceeded`) are returned to the caller without
being permanently cached in `RUNS_DIR`, so retrying after provider recovery
executes cleanly. Run identity (SPEC §7.3) covers the package, arm, provider
mode, model, framing, hidden rendering, budget, limits (including
`INGESTION_MAX_CELLS`, default `200000` for materialized `DocumentIR` vs
`1000000` for streaming cell scan), pricing, and the rules, gate, prompt, and
schema hashes. For LLM arms it also covers the wire-level provider knobs
(`LLM_MAX_OUTPUT_TOKENS`, `LLM_REASONING_EFFORT`, `LLM_REASONING_FORMAT`, and
`LLM_PROVIDER_MODEL`, hashed into `llm_request_sha`), so changing any of them
produces a new `run_id` instead of returning a run created with the old values.

## Sealed evaluation

Sealed runs (`--split test`, `twins_test`, `test_redraw`, or `test_v2`) follow ADR-003 / ADR-005:

```bash
uv run python -m evals lock hashes            # the values `lock freeze` records
uv run python -m evals probe --model <id> --max-usd 0.05   # live capability probe
uv run python -m evals run --split test --subset repeats --repeat 1 ...   # k = 3 subset
uv run python -m evals analyze                # H1-H5 summary; --scratch for a dry run
```

- A sealed run refuses an unfrozen lock, and any `rules_sha`, `gate_config_sha`,
  `prompt_sha`, `schema_sha`, `scorer_version`, manifest hash, or `N_final`
  that differs from it. Change a frozen value only with `lock amend --reason`.
- Every tracked sealed run and every live sealed recording appends one entry to
  `evals/results/sealed_access_log.jsonl` (`--reason`, default `confirmatory`).
  Scratch runs and `verify-results` reproductions never append.
- `probe` sends the capability probe and one tiny structured call through the
  runner's client, then prints the capabilities, the returned model ID, and each
  reply's numeric usage block. `--provider-model` routes the request through a
  router's model name while results keep the clean ID; `--out-fixture` saves the
  exchange as a cassette, and `--replay` re-reads one offline.
- `analyze` writes `evals/results/confirmatory-summary.json`; `verify-results`
  re-derives it and fails on any difference, and `report` publishes it in the
  README `hypotheses` block beside `docs/assets/frontier.svg`.

## Checks

Every target runs offline and prints a `Fix:` or `Explain:` line on failure.

| `make` target | What fails | Command it prints |
|---|---|---|
| `lock` | `uv.lock` is out of date | run `uv lock` and commit `uv.lock` |
| `lint` | `ruff check` | `uv run ruff check --fix .` |
| `format` | `ruff format --check` | `uv run ruff format .` |
| `types` | `mypy` | `uv run mypy` (each error names `file:line`) |
| `test` | `pytest` | `uv run pytest -x --hypothesis-profile=ci` |
| `boundaries` | an import crosses the SPEC §1 layering | move the import behind an allowed layer |
| `confidentiality` | a term from the local `DEE_LOCAL_DENYLIST` (or a committed denylist entry) in a tracked file, the corpus, or a cassette | reword the reported line (path, line, and category are printed, never the term) |
| `secrets` | a credential, email, phone, or scratch path in a tracked file | remove the value; keep secrets in an untracked `.env` |
| `external-hygiene` | an external dataset or cassette is tracked | untrack everything under `data/external/` and `evals/cassettes/external/` |
| `synth-verify` | the regenerated dev split or sealed test manifest drifted | `make data` and commit, or revert the generator change |
| `drift` | README generated blocks or `docs/assets/frontier.svg` differ from `evals/results/` | `uv run python -m evals report` and commit both; never edit metrics |
| `results` | a tracked result does not reproduce by replay, or the confirmatory summary differs from its re-derivation | regenerate it from a clean tree by replay (or `python -m evals analyze`), then commit |
| `prereg` | the pre-registration lock is invalid | fix the lock or the history it names (ADR-003) |
| `demo` | a step exits non-zero, a socket opened, or the replayed frontier differs from the committed result | the failing `dee` command and its error code are printed; see below |

## Troubleshooting

The API returns every error as `application/problem+json` with `type`,
`title`, `status`, `detail`, and `code`; ingestion errors add a `context`
object. The CLI prints `dee <command>: <code>: <message>`, then
`Explain: see <code> in docs/runbook.md`, and exits 2.

### Requests

| Code | HTTP | Cause | What to do |
|---|---|---|---|
| `request.invalid` | 400 | Not multipart; no workbook or more than one; an unknown form field (including `provider_mode` and ablation knobs); an unknown arm; `budget_usd` not a number or outside `0..MAX_USD_PER_RUN` | Send `files` (one workbook, 0–20 `.txt`/`.md`), and optionally `arm` and `budget_usd`. |
| `request.timeout` | 408 | The upload body did not finish arriving within `UPLOAD_READ_TIMEOUT_S` (default 15 s), as from a stalled or very slow client | Retry on a faster link, or raise `UPLOAD_READ_TIMEOUT_S` on the server for large packages over slow networks. |
| `request.too_large` | 413 | The body exceeded 32 MiB (`Content-Length` or streamed bytes) | Split the package; the limit is part of `IngestionLimits`. |
| `arm.unavailable_in_provider_mode` | 422 | An LLM arm on a `deterministic` server or CLI | Ask for `arm=deterministic`, or run with `PROVIDER_MODE=replay` or `live`. |
| `run.not_found` | 404 | No stored run with that ID, or a malformed ID | IDs are `run_` plus 32 hex digits, as returned in `Location`. Check `RUNS_DIR`. |
| `route.not_found` | 404 | No such endpoint | The endpoints are `POST /v1/extractions`, `GET /v1/extractions/{run_id}`, `GET /healthz`. |
| `internal.error` | 500 | An unexpected failure | The JSON log line `request.failed` carries the error type; the message is never returned. |

### Ingestion (SPEC §3)

| Code | HTTP | Cause | What to do |
|---|---|---|---|
| `ingestion.not_zip` | 415 | The workbook is not a ZIP container | Upload an `.xlsx` workbook. |
| `ingestion.legacy_or_encrypted` | 415 | A legacy `.xls` or an encrypted workbook | Re-save as an unencrypted `.xlsx`. |
| `ingestion.unsupported_workbook` | 415 | A macro-enabled or non-spreadsheet package | Re-save as a plain `.xlsx`. |
| `ingestion.corrupt_zip` | 422 | A CRC or size mismatch | Re-export the workbook; the archive lies about its contents. |
| `ingestion.missing_part` | 422 | A required OOXML part is absent | Re-export the workbook. |
| `ingestion.malformed_package` | 422 | A relationship targets outside the package, or a duplicate `doc_id` | Rename duplicate files; re-export the workbook. |
| `ingestion.malformed_xml` | 422 | A part is not well-formed XML (`context` has line and column) | Re-export the workbook. |
| `ingestion.forbidden_dtd` | 422 | A part declares a DTD or entity | Refused by design; re-export without it. |
| `ingestion.text_decode` | 422 | An addendum is not UTF-8 | Re-encode the addendum as UTF-8. |
| `ingestion.limit.documents` | 413 | Workbook over 25 MiB, more than 20 addenda, or an addendum over 1 MiB | Split the package. |
| `ingestion.limit.decompressed` | 413 | Declared or inflated size over 128 MiB per part or 512 MiB total | Refused by design (decompression bomb guard). |
| `ingestion.limit.compression_ratio` | 413 | A member compresses more than 200:1 | Refused by design (decompression bomb guard). |
| `ingestion.limit.cells` | 413 | More than `INGESTION_MAX_CELLS` non-empty cells (`200,000` default for service/CLI `DocumentIR`, `1,000,000` for streaming scan) | Split the workbook or raise `INGESTION_MAX_CELLS` if RAM allows. |
| `ingestion.limit.sheets` | 413 | More than 256 sheets | Split the workbook. |
| `ingestion.limit.members` | 413 | More than 2,000 ZIP members | Re-export the workbook. |
| `ingestion.limit.wall_clock` | 413 | Ingestion took over 30 s | Split the workbook. |

### Providers, replay, and configuration

| Code | Where | Cause | What to do |
|---|---|---|---|
| `replay.cassette_miss` | 422, CLI exit 2 | The cassette has no recording of a request the run needs | Match the recording's model, reasoning effort, output cap, framing, and hidden rendering, or record it in `live` under an approved cap. |
| `provider.auth_failed` | 502, CLI exit 2 | The provider answered 401 or 403 | Check `LLM_API_KEY` for `LLM_BASE_URL`; the key is never echoed. |
| `provider.pricing_missing` | startup, CLI exit 2 | `replay` or `live` without all three `LLM_*_COST_PER_1M` prices | Set all three for `LLM_MODEL`. |
| `config.invalid` | startup, CLI exit 2 | An unknown mode, exporter, or log level; `replay` without an existing `CASSETTE_PATH`; `live` without `LLM_BASE_URL`; a bad number; `otlp` without an endpoint or without the `otlp` extra | Fix the variable named in the message. |
| `verify.package_mismatch` | CLI exit 2 | `dee verify` got files whose semantic hash differs from the run's package | Pass the exact files the run was extracted from. |
| `io.error` | CLI exit 2 | A file could not be read or written | Check the path printed with it. |

`dee verify` exits 1, not 2, when the files match but a claim fails: each
failure prints `verify: FAILED <item>: <field> failed citation verification`
(or the removed item or rejected amendment), then a total.
