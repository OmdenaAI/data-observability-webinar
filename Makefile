.PHONY: help setup generate build run check train check-drift alert preflight \
        slides narrate-part3 narrate-part4 docs impact status slo heartbeat \
        inject-schema inject-volume inject-freshness inject-freshness-warn \
        inject-drift inject-drift-tenure reset clean
.DEFAULT_GOAL := help

# Absolute path to the DuckDB file, shared by the generator and dbt.
export DUCKDB_PATH := $(CURDIR)/data/churn.duckdb

# Prefer the project virtualenv's tools if it exists, so `make <target>` works
# whether or not you've run `source .venv/bin/activate` first. Falls back to
# whatever is on PATH. Absolute paths so they survive `cd dbt`.
VENV_BIN := $(CURDIR)/.venv/bin
PYTHON := $(shell test -x "$(VENV_BIN)/python3" && echo "$(VENV_BIN)/python3" || echo python3)
DBT := $(shell test -x "$(VENV_BIN)/dbt" && echo "$(VENV_BIN)/dbt" || echo dbt)

help:  ## Show the available commands
	@echo ""
	@echo "  Churn Observability Demo - commands"
	@echo "  -----------------------------------"
	@echo "  make setup     Install dependencies (run once)"
	@echo "  make run       Generate fresh data and build the feature table"
	@echo "  make check        Run the data checks (freshness + quality tests)"
	@echo "  make train        Train the churn model + save the drift reference"
	@echo "  make check-drift  Check the current data for distribution drift"
	@echo "  make status       One-glance liveness: is the pipeline running + healthy?"
	@echo "  make alert        Run all checks + alert (Slack or console) on any failure"
	@echo "  make preflight    Pre-talk readiness check (deps, artifacts, healthy data)"
	@echo "  make slides       Render the Part 3 + 4 slide decks to PDF"
	@echo "  make narrate-part3 / narrate-part4   Read the talk aloud (rehearsal)"
	@echo "  make docs         Build + serve the dbt lineage graph (localhost:8080)"
	@echo "  make impact       Lineage impact analysis (what each source feeds)"
	@echo "  make slo          SLO / error-budget status per pillar"
	@echo "  make heartbeat    Dead-man's switch: alert if the monitor stops running"
	@echo ""
	@echo "  Break it (Day 3 demo) - each trips one check:"
	@echo "  make inject-schema     Blank a column   -> not_null test fails"
	@echo "  make inject-volume     Drop rows        -> row-count test fails"
	@echo "  make inject-freshness  Stale data       -> freshness check errors"
	@echo "  make inject-freshness-warn  Aging 12-24h -> freshness WARN (P3)"
	@echo "  make inject-drift      Shift a feature  -> drift check fails"
	@echo "  make inject-drift-tenure  Shift tenure_days -> Evidently PSI > 0.25"
	@echo ""
	@echo "  make reset     Reset back to clean, healthy data"
	@echo "  make clean     Delete the local database and build files"
	@echo ""

setup:  ## Install Python deps (run once)
	$(PYTHON) -m pip install -r requirements.txt

generate:  ## Generate synthetic raw data into DuckDB
	$(PYTHON) generate_data.py

build:  ## (internal) build the feature table from whatever raw data is present
	cd dbt && $(DBT) run --profiles-dir .

run: generate build  ## Generate data, then build the feature table with dbt

check:  ## Run freshness + data quality checks
	@echo ">>> Freshness check"
	cd dbt && $(DBT) source freshness --profiles-dir .
	@echo ">>> Data quality tests"
	cd dbt && $(DBT) test --profiles-dir .

train:  ## Train the churn model + save the Evidently drift reference (run on healthy data)
	$(PYTHON) train_model.py

check-drift:  ## Check current data for distribution drift vs the healthy reference
	$(PYTHON) check_drift.py

alert:  ## Run all four checks and fire a Slack/console alert on any failure
	$(PYTHON) run_checks.py

preflight:  ## Pre-talk readiness check: deps, artifacts, healthy data, alert config
	$(PYTHON) preflight.py

slides:  ## Render the Part 3 + 4 decks to PDF in slides/dist/ (needs Node/npx)
	@mkdir -p slides/dist
	npx --yes @marp-team/marp-cli@latest slides/part3-landscape.md --pdf -o slides/dist/part3-landscape.pdf
	npx --yes @marp-team/marp-cli@latest slides/part4-demo.md --pdf -o slides/dist/part4-demo.pdf
	@echo ">>> Slides rendered to slides/dist/"

narrate-part3:  ## Read the Part 3 script aloud (macOS say); --step pauses per slide
	$(PYTHON) narrate.py slides/part3-script.md --step

narrate-part4:  ## Read the Part 4 script aloud (macOS say); --step pauses per slide
	$(PYTHON) narrate.py slides/part4-script.md --step

impact:  ## Lineage impact analysis: what each raw source feeds downstream
	$(PYTHON) impact.py

status:  ## One-glance liveness: is the pipeline running + healthy?
	$(PYTHON) status.py

slo:  ## Show the SLO / error-budget status per pillar (from run history)
	$(PYTHON) metrics.py

heartbeat:  ## Dead-man's switch: alert if the monitor hasn't run recently (schedule via cron)
	$(PYTHON) heartbeat.py

docs:  ## Build + serve the dbt lineage graph at http://localhost:8080 (Ctrl-C to stop)
	cd dbt && $(DBT) docs generate --profiles-dir .
	@echo ">>> Opening the lineage graph — click the green circle (bottom-right) in the site"
	cd dbt && $(DBT) docs serve --profiles-dir .

# ---- Day 3 failure injections ----
# Each breaks the raw data one way; schema/volume/drift then rebuild the feature
# table so the breakage flows through. Run a check afterwards to see it caught.

inject-schema:  ## Break: a column arrives empty (-> not_null test fails)
	$(PYTHON) inject_failure.py schema
	$(MAKE) build

inject-volume:  ## Break: rows drop out (-> row-count test fails)
	$(PYTHON) inject_failure.py volume
	$(MAKE) build

inject-freshness:  ## Break: data goes stale (-> `dbt source freshness` errors)
	$(PYTHON) inject_failure.py freshness

inject-freshness-warn:  ## Warn: data aging 12-24h (-> freshness WARN -> P3 alert)
	$(PYTHON) inject_failure.py freshness-warn

inject-drift:  ## Break: a feature distribution shifts (-> drift check fails)
	$(PYTHON) inject_failure.py drift
	$(MAKE) build

inject-drift-tenure:  ## Break: tenure_days distribution shifts (-> Evidently PSI > 0.25)
	$(PYTHON) inject_failure.py drift-tenure
	$(MAKE) build

reset: clean run  ## Wipe everything and rebuild healthy data
	@echo ">>> Reset complete - data is healthy again"

clean:  ## Remove the local database and dbt build artifacts
	rm -rf data
	rm -rf dbt/target dbt/dbt_packages dbt/logs
