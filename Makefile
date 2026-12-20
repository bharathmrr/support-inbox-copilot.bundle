PYTHON ?= python3
VENV   ?= .venv
BIN    := $(VENV)/bin

.PHONY: help install process serve run test lint format clean

help:
	@echo "make run      - install, process the inbox and start the dashboard (one command)"
	@echo "make process  - process the inbox and write output/ files only"
	@echo "make serve    - start the dashboard on existing output"
	@echo "make test     - run the automated test suite"
	@echo "make lint     - run ruff"

$(BIN)/activate:
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install --upgrade pip -q
	$(BIN)/pip install -e ".[dev]" -q

install: $(BIN)/activate

process: install
	$(BIN)/support-inbox-copilot process

serve: install
	$(BIN)/support-inbox-copilot serve

run: install
	$(BIN)/support-inbox-copilot run

test: install
	$(BIN)/pytest

lint: install
	$(BIN)/ruff check src tests
	$(BIN)/ruff format --check src tests

format: install
	$(BIN)/ruff format src tests
	$(BIN)/ruff check --fix src tests

clean:
	rm -rf $(VENV) .pytest_cache .ruff_cache build dist src/*.egg-info
