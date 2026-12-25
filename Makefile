# One entry point for the checks and the lab. The pipeline calls the same targets.
SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help

# A global PYTHONPATH, such as the one of a sourced ROS 2, would come before the virtual environment.
unexport PYTHONPATH

RUN := uv run --locked
ONCE := docker compose run --rm --no-TTY

.PHONY: help env databases build up running demo drill status down clean format lint long test \
	check mutants audit

help: ## List the targets
	@awk -F ':.*## ' '/^[a-z-]+:.*## / { printf "  %-11s %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

# --- the lab

env: ## Write .env, or add to it what is missing
	@scripts/env.sh

databases: env ## Oracle with its users and tables: all that the tests need
	scripts/databases.sh

build: ## The two images
	docker compose build desk fake-atlassian

up: databases build ## The whole lab: a bank with a month of history, the desk, the fakes
	docker compose up --detach --wait fake-atlassian || { \
		echo "If another program has one of the ports, change it in .env, and again: make up" >&2; exit 1; }
	$(ONCE) setup
	$(ONCE) desk rule-desk bootstrap
	$(ONCE) history
	docker compose up --detach --wait
	@echo
	@echo "Bitbucket   http://$$(docker compose port fake-atlassian 7990)"
	@echo "Jira        http://$$(docker compose port fake-atlassian 8080)"
	@echo "Confluence  http://$$(docker compose port fake-atlassian 8090)"
	@echo "The desk    http://$$(docker compose port desk 8701)/healthz"
	@echo "Next: make demo"

running:
	@[[ -n $$(docker compose ps --quiet desk) ]] || { \
		echo "the lab is not running, start it with: make up" >&2; exit 1; }

demo: running ## Two changes on their whole way, one kept and one rolled back: five minutes
	$(ONCE) demo

drill: running ## Bad rules in production, and the desk and the products are killed: a minute and a half
	@scripts/drill.sh

status: running ## Which rules are in force, and what is on its way
	@docker compose exec desk rule-desk status

down: ## Stop the lab and keep its data
	docker compose --profile tools down

clean: ## Stop the lab and DELETE its data
	docker compose --profile tools down --volumes

# --- the code

format: ## Format, and fix what the linter can fix
	$(RUN) ruff format .
	$(RUN) ruff check --fix .

lint: ## Everything that needs no database: format, lint, import rules, types, shell scripts
	$(RUN) ruff format --check .
	$(RUN) ruff check .
	$(RUN) lint-imports
	$(RUN) mypy
	$(RUN) shellcheck scripts/*.sh db/setup/*.sh

long: ## Files of more than 500 lines, which do several jobs. There are none
	@git ls-files 'src/*.py' 'lab/*.py' 'tests/*.py' | xargs wc --lines \
		| awk '$$2 != "total" && $$1 > 500 {print $$2, $$1; long = 1} END {exit long}'

test: ## The tests, with the floor for coverage. Those on Oracle need `make databases`
	$(RUN) coverage erase
	$(RUN) coverage run -m pytest
	$(RUN) coverage combine --quiet
	$(RUN) coverage report

check: lint long test ## Everything the pipeline runs on the code

# The floor only goes up. `mutmut results` lists the survivors, and `mutmut show` one of them.
load: ## How fast one to eight engines decide, and whether they stay right while they are killed: a minute
	$(RUN) python -m lab.load

mutants: ## Break the core in 2,300 ways. The tests have to notice 97 % of them: two minutes
	uv run --locked --group mutants mutmut run
	uv run --locked --group mutants mutmut export-cicd-stats
	@$(RUN) python -c "import json; s = json.load(open('mutants/mutmut-cicd-stats.json')); \
		n = s['killed'] / s['total']; print(f'{n:.1%} of {s[\"total\"]} mutants killed'); \
		raise SystemExit(n < 0.97)"

audit: ## Known holes in the dependencies
	uv export --locked --no-dev --no-emit-project --quiet --output-file .requirements.audit
	$(RUN) pip-audit --disable-pip --require-hashes --requirement .requirements.audit
