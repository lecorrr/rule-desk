# One entry point for the checks. The pipeline calls the same targets.
SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help

# A global PYTHONPATH, such as the one of a sourced ROS 2, would come before the virtual environment.
unexport PYTHONPATH

RUN := uv run --locked

.PHONY: help format lint long test check mutants audit

help: ## List the targets
	@awk -F ':.*## ' '/^[a-z-]+:.*## / { printf "  %-11s %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

format: ## Format, and fix what the linter can fix
	$(RUN) ruff format .
	$(RUN) ruff check --fix .

lint: ## Without running it: format, lint, import rules, types
	$(RUN) ruff format --check .
	$(RUN) ruff check .
	$(RUN) lint-imports
	$(RUN) mypy

long: ## Files of more than 500 lines, which do several jobs. There are none
	@git ls-files 'src/*.py' 'lab/*.py' 'tests/*.py' | xargs wc --lines \
		| awk '$$2 != "total" && $$1 > 500 {print $$2, $$1; long = 1} END {exit long}'

test: ## The tests, with the floor for coverage
	$(RUN) coverage erase
	$(RUN) coverage run -m pytest
	$(RUN) coverage combine --quiet
	$(RUN) coverage report

check: lint long test ## Everything the pipeline runs on the code

# The floor only goes up. `mutmut results` lists the survivors, and `mutmut show` one of them.
mutants: ## Break the core in 2,300 ways. The tests have to notice 97 % of them: two minutes
	uv run --locked --group mutants mutmut run
	uv run --locked --group mutants mutmut export-cicd-stats
	@$(RUN) python -c "import json; s = json.load(open('mutants/mutmut-cicd-stats.json')); \
		n = s['killed'] / s['total']; print(f'{n:.1%} of {s[\"total\"]} mutants killed'); \
		raise SystemExit(n < 0.97)"

audit: ## Known holes in the dependencies
	uv export --locked --no-dev --no-emit-project --quiet --output-file .requirements.audit
	$(RUN) pip-audit --disable-pip --require-hashes --requirement .requirements.audit
