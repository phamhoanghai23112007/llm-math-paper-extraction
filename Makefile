# Convenience runner for the extraction + consolidator project.
# Usage: `make help`. Offline targets need no API keys; LLM targets are marked.

VENV      := .venv-pipeline
PY        := $(abspath $(VENV))/bin/python
COMMITTEE := claude-sonnet-4-6,gemini-3.5-flash,gpt-5.4

.DEFAULT_GOAL := help

help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-12s\033[0m %s\n",$$1,$$2}'

install: ## Create venv + install requirements
	python3 -m venv $(VENV) && "$(PY)" -m pip install -r requirements.txt

# ---- Consolidator pipeline ----
# The JUDGE is the consolidator's LLM. Swap it with JUDGE=openai JUDGE_MODEL=gpt-5.6.
# JUDGE_OUT keeps an experiment in its own dir; PAPER/PID limit it to a few problems.
JUDGE       ?= gemini
JUDGE_MODEL ?=
JUDGE_OUT   ?= ../output/consolidated
DIR         ?= consolidated
PAPER       ?=
PID         ?=
_JMENV = $(if $(strip $(JUDGE_MODEL)),$(MODELENV_$(JUDGE))="$(JUDGE_MODEL)")

judge: ## [LLM] Run the judge. Swap judge: make judge JUDGE=openai JUDGE_MODEL=gpt-5.6 JUDGE_OUT=../output/consolidated_gpt56 [PAPER=.. PID=.. RESUME=1]
	cd eval && PAPER="$(PAPER)" PID="$(PID)" RESUME="$(RESUME)" $(_JMENV) "$(PY)" judge.py --model $(JUDGE) --providers $(COMMITTEE) --out $(JUDGE_OUT) $${PAPER:+--paper "$$PAPER"} $${PID:+--pid "$$PID"} $${RESUME:+--resume}

assemble: ## Assemble judge decisions -> result.json (offline). Custom dir: make assemble DIR=consolidated_gpt56
	cd eval && "$(PY)" assemble.py --dir $(DIR)

TAG ?=
sc-merge: ## Merge 3 SC runs consolidated_<TAG>_sc1/2/3 -> consolidated_<TAG>, assemble, refresh CSV. e.g. make sc-merge TAG=gm36
	cd eval && "$(PY)" sc_merge.py --runs ../output/consolidated_$(TAG)_sc1 ../output/consolidated_$(TAG)_sc2 ../output/consolidated_$(TAG)_sc3 --out ../output/consolidated_$(TAG)
	cd eval && "$(PY)" assemble.py --dir consolidated_$(TAG)
	cd eval && "$(PY)" eval_calc.py --csv --csv-out eval_results.csv

eval: ## Print the headline consolidated-vs-models table (offline)
	cd eval && "$(PY)" eval_consolidated.py

csv: ## Regenerate eval_results.csv for the notebook (offline)
	cd eval && "$(PY)" eval_calc.py --csv --csv-out eval_results.csv

figures: ## Generate result charts (PNG) from the CSV (offline)
	cd eval && "$(PY)" make_figures.py

all: assemble eval csv figures ## Offline chain: assemble -> eval -> csv -> figures

report: csv figures ## Refresh CSV + figures for the report (offline)

# ---- Extraction ----
# Run a model over the PDFs into output/<MODEL>/. The model id is the exact
# deployment/model string your API exposes (e.g. gpt-5.6). Same API/keys as the
# existing provider — only the model id changes.
PROVIDER ?= openai
MODEL    ?= gpt-5.6-sol
PDFS     ?= data/*.pdf
OUT      ?= output/$(MODEL)
MODELENV_openai    := OPENAI_MODEL
MODELENV_anthropic := ANTHROPIC_MODEL
MODELENV_gemini    := GEMINI_MODEL

extract: ## [LLM] Extract with a model -> output/<MODEL>/. e.g. make extract MODEL=gpt-5.6
	$(MODELENV_$(PROVIDER))="$(MODEL)" "$(PY)" src/main.py $(PDFS) --output-dir "$(OUT)" --provider $(PROVIDER)

clean: ## Remove __pycache__ dirs
	find . -name __pycache__ -type d -prune -exec rm -rf {} +

.PHONY: help install judge assemble sc-merge eval csv figures all report extract clean
