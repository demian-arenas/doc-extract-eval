# Every check runs alone and offline, and prints the command that fixes or explains a failure.
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

RUN := uv run --frozen --offline
SPLIT ?= pilot
ARMS ?= llm_only,llm_only_verified

# run-check NAME, COMMAND, FIX-HINT
define run-check
	@echo "==> $(1)"; $(2) || { echo "FAILED $(1). $(3)"; exit 1; }
endef

.PHONY: help setup check check-fast precommit lock lint format types test boundaries confidentiality secrets \
	secrets-history external-hygiene synth-verify drift results prereg report demo data eval bench eval-live external

help:
	@echo "make setup      install the locked dev environment and the git pre-commit hook"
	@echo "make check-fast fast offline verification (~30–60 s: lint, mypy, lock, drift, core tests)"
	@echo "make check      full offline CI suite (~10-13 min local; replays all 12 cassettes)"
	@echo "make precommit  the fast subset the pre-commit hook runs"
	@echo "make data    regenerate the dev split (manifest, gold, and gitignored binaries)"
	@echo "make report  re-render the README generated blocks from evals/results"
	@echo "make eval MODEL=ID [SPLIT=pilot] [ARMS=...] [SCRATCH=1]  replay the arms offline"
	@echo "make eval-live MODEL=ID MAX_USD=X [SPLIT=pilot] [ARMS=...]  record live (costs money;"
	@echo "    needs LLM_BASE_URL and LLM_API_KEY exported, and MAX_USD within the lock's dev cap)"
	@echo "make bench [SCRATCH=1]  the 10M-cell RSS tests, then the stamped ingestion benchmark"
	@echo "    (machine-dependent, about 20 minutes; writes evals/results/ingestion-benchmark.json)"
	@echo "make external [MODEL=ID PROVIDER_MODE=replay|live MAX_USD=X]  opt-in ExtractBench track"
	@echo "    (without MODEL: fetch -> screen -> official scorer smoke check at zero API cost)"
	@echo "make demo    offline end-to-end demo: ingest, deterministic + replayed LLM extraction,"
	@echo "    verification, and the dev frontier (no API key, network refused, under a minute)"

setup:
	uv sync --frozen
	git config core.hooksPath tools/git-hooks
	@echo "setup: environment synced; pre-commit hook active (core.hooksPath=tools/git-hooks)"

check: lock lint format types test boundaries confidentiality secrets secrets-history external-hygiene \
	synth-verify drift results prereg
	@echo "check: all gates passed"

check-fast: lock lint format types boundaries secrets external-hygiene drift prereg
	$(call run-check,core tests,$(RUN) pytest -q tests/unit/test_stats.py tests/unit/test_service_and_eval_hardening.py tests/integration/test_api.py,Run \`uv run pytest -x\` to inspect failures.)
	@echo "check-fast: passed"

precommit: lint format boundaries confidentiality secrets external-hygiene
	@echo "precommit: fast checks passed"

lock:
	$(call run-check,uv lock --check,uv lock --check --offline,Fix: run \`uv lock\` and commit uv.lock.)

lint:
	$(call run-check,ruff check,$(RUN) ruff check .,Fix: run \`uv run ruff check --fix .\` and fix what remains.)

format:
	$(call run-check,ruff format --check,$(RUN) ruff format --check .,Fix: run \`uv run ruff format .\`.)

types:
	$(call run-check,mypy,$(RUN) mypy,Explain: run \`uv run mypy\`; each error names file:line.)

test:
	$(call run-check,pytest,$(RUN) pytest -q --hypothesis-profile=ci,Explain: run \`uv run pytest -x --hypothesis-profile=ci\` to stop at the first failure.)

boundaries:
	$(call run-check,import boundaries,$(RUN) python -m tools.check_boundaries,See the fix line above.)

confidentiality:
	$(call run-check,confidentiality scan,$(RUN) python -m tools.scan_confidentiality,See the fix line above.)

secrets:
	$(call run-check,PII and secret scan,$(RUN) python -m tools.scan_secrets,See the fix line above.)

# Every blob in git history, plus empty committed denylists in every commit (about a minute).
secrets-history:
	$(call run-check,git history secret and denylist scan,$(RUN) python -m tools.scan_secrets --git-history,See the fix line above.)

external-hygiene:
	$(call run-check,external data hygiene,$(RUN) python -m tools.check_external_hygiene,See the fix line above.)

synth-verify:
	$(call run-check,synthetic dev drift,$(RUN) python -m evals synth verify --split dev,See the fix line above.)
	$(call run-check,sealed test manifest,$(RUN) python -m evals synth verify --split test,See the fix line above.)
	$(call run-check,sealed test_v2 manifest,$(RUN) python -m evals synth verify --split test_v2,See the fix line above.)

drift:
	$(call run-check,README drift,$(RUN) python -m evals report --check,See the fix line above.)

results:
	$(call run-check,results reproduction gate,$(RUN) python -m evals verify-results,See the fix line above.)

prereg:
	$(call run-check,pre-registration lock,$(RUN) python -m evals lock check,See the fix line above.)

report:
	$(RUN) python -m evals report

data:
	$(RUN) python -m evals synth generate --split dev

# Offline and free: provider credentials are unset and every socket connection is refused.
demo:
	env -u LLM_API_KEY -u LLM_BASE_URL -u OTEL_EXPORTER_OTLP_ENDPOINT $(RUN) python -m evals demo

# Offline and free: replays recorded cassettes; MODEL needs an evals/pricing.toml entry.
eval:
	@test -n "$(MODEL)" || { echo "make eval: set MODEL=<model ID with an evals/pricing.toml entry and a recorded cassette>"; exit 2; }
	$(RUN) python -m evals run --split $(SPLIT) --arms $(ARMS) --provider-mode replay --model $(MODEL) $(if $(SCRATCH),--scratch,)

# Machine-dependent and slow; needs the bench dependency group. A tracked report needs a clean tree.
bench:
	$(RUN) --group bench pytest -q -m bench
	$(RUN) --group bench python -m evals bench ingest --dense $(if $(SCRATCH),--scratch,)

# Costs money: records cassettes under evals/cassettes/ and writes a scratch report. The key stays
# in the environment; the runner refuses a MAX_USD above the lock's owner-approved spend cap.
eval-live:
	@test -n "$(MODEL)" || { echo "make eval-live: set MODEL=<model ID with an evals/pricing.toml entry>"; exit 2; }
	@test -n "$(MAX_USD)" || { echo "make eval-live: set MAX_USD=<cap within the lock's spend_caps_usd>"; exit 2; }
	@test -n "$${LLM_BASE_URL:-}" && test -n "$${LLM_API_KEY:-}" || { echo "make eval-live: export LLM_BASE_URL and LLM_API_KEY (never write them to a file)"; exit 2; }
	$(RUN) python -m evals run --split $(SPLIT) --arms $(ARMS) --provider-mode live --model $(MODEL) --max-usd $(MAX_USD)

# Opt-in ExtractBench external track (SPEC §6.7); never runs in default CI.
# Uses --isolated --extra external so default .venv stays free of optional external deps.
EXTERNAL_RUN := uv run --frozen --isolated --extra external
PROVIDER_MODE ?= replay
EXTERNAL_ARMS ?= llm_only,llm_only_verified
external:
	$(EXTERNAL_RUN) python -m evals external fetch
	$(EXTERNAL_RUN) python -m evals external screen
	@if [ -n "$(MODEL)" ]; then \
		if [ "$(PROVIDER_MODE)" = "live" ] && [ -z "$(MAX_USD)" ]; then \
			echo "make external: live mode requires MAX_USD=<cap>"; exit 2; \
		fi; \
		$(EXTERNAL_RUN) python -m evals external run \
			--arms $(EXTERNAL_ARMS) \
			--provider-mode $(PROVIDER_MODE) \
			--model $(MODEL) \
			$(if $(MAX_USD),--max-usd $(MAX_USD),) \
			$(if $(LIMIT),--limit $(LIMIT),); \
		RUN_DIR=$$(ls -1dt data/external/extractbench/runs/external_q60__* | head -n 1); \
		$(EXTERNAL_RUN) python -m evals external score --run-dir "$$RUN_DIR" $(if $(SCRATCH),--scratch,); \
	else \
		$(EXTERNAL_RUN) python -m evals external score --smoke $(if $(LIMIT),--limit $(LIMIT),); \
	fi
