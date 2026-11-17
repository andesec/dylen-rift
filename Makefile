PYTHON ?= python3
COMPOSE ?= docker compose
IMAGE ?= dylen-pt
GATEWAY_IMAGE ?= dylen-pt-gateway
ENTRYPOINT ?= app

.DEFAULT_GOAL := help

.PHONY: help install dev tui cli run dev-stop lint format format-check fix typecheck test cl clean \
        hooks-install up runtime-build docker-build docker-up docker-run docker-shell security-sca security-sast gp

help: ## Show available targets
	@awk 'BEGIN {FS = ":.*##"; printf "Usage: make <target>\n\n"} /^[a-zA-Z0-9_-]+:.*##/ {printf "  %-18s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

install: ## Sync python and desktop dependencies
	uv sync --all-extras
	@if [ ! -d desktop/node_modules ]; then \
		echo "Installing desktop app dependencies..."; \
		npm --prefix desktop install; \
	fi

dev: ## Run the desktop app
	@set -a; [ -f .env ] && . ./.env; set +a; \
	if [ ! -d desktop/node_modules ]; then \
		echo "Installing desktop app dependencies..."; \
		npm --prefix desktop install; \
	fi; \
	echo "Starting Dylen Rift desktop app..."; \
	npm --prefix desktop run dev

tui: cli ## Run the terminal console UI
cli: ## Run the terminal console UI
	@set -a; [ -f .env ] && . ./.env; set +a; \
	echo "Starting Dylen Rift terminal TUI..."; \
	uv run python -m $(ENTRYPOINT)

run: install ## Install dependencies, then run desktop app
	@$(MAKE) dev

dev-stop: ## Stop Docker services
	$(COMPOSE) down --remove-orphans

lint: ## Run the linter
	uv run ruff check .

format: ## Format code
	uv run ruff format .

format-check: ## Check formatting only
	uv run ruff format --check .

fix: ## Auto-fix lint issues and format
	uv run ruff check --fix .
	uv run ruff format .
	@$(MAKE) lint

typecheck: ## Run static type checks
	uv run mypy .

test: ## Run the test suite (skips if none found)
	@num_tests=$$(uv run pytest --collect-only --quiet 2>/dev/null | awk '/tests collected/{print $$1; exit}'); \
	num_tests=$${num_tests:-0}; \
	if [ "$$num_tests" -eq 0 ]; then \
		echo "No tests found, skipping test execution"; \
	else \
		echo "Found $$num_tests test objects, running tests..."; \
		uv run pytest || exit $$?; \
	fi

cl: ## Clean the logs directory
	@if [ -d logs ]; then \
		rm -f logs/* 2>/dev/null || true; \
		echo "Logs directory contents deleted."; \
	else \
		echo "No logs directory found, nothing to clean."; \
	fi

clean: cl ## Remove caches and build artifacts
	@rm -rf .mypy_cache .ruff_cache .pytest_cache build dist *.egg-info 2>/dev/null || true
	@echo "Caches and build artifacts removed."

hooks-install: ## Install git hooks
	@git config core.hooksPath .githooks
	@chmod +x .githooks/pre-commit 2>/dev/null || true
	@echo "OK: core.hooksPath set to .githooks"

up: runtime-build ## Build and run everything (Postgres + browser + app console + Juice Shop)
	@set -a; [ -f .env ] && . ./.env; set +a; \
	COMPOSE_PROFILES="$${COMPOSE_PROFILES-juice-shop}" \
	$(COMPOSE) up --build --attach app

runtime-build: ## Build the controlled worker and pinned gateway images
	docker build --target production -t $(IMAGE):latest .
	docker build --target gateway -t $(GATEWAY_IMAGE):latest .

docker-build: runtime-build ## Build the controlled runtime images

docker-up: ## Start browser + Postgres in the background
	$(COMPOSE) up -d --build

docker-run: ## Run the console app in Docker (starts browser + Postgres)
	$(COMPOSE) run --rm app

docker-shell: ## Open a shell inside the image
	docker run --rm -it $(IMAGE) /bin/bash

security-sca: ## Run Snyk SCA scan
	@command -v snyk >/dev/null 2>&1 || { echo "Error: snyk CLI not found"; exit 1; }
	uv export --format requirements-txt --no-hashes --output-file requirements.txt
	@snyk test --file=requirements.txt --package-manager=pip --severity-threshold=high || true
	@rm -f requirements.txt

security-sast: ## Run Bandit + Semgrep SAST scans
	@mkdir -p reports
	uv run bandit -r $(ENTRYPOINT) -f json -o reports/bandit-report.json --severity-level medium || true
	uv run semgrep scan --config p/security-audit --config p/python --json \
		--output reports/semgrep-report.json $(ENTRYPOINT) || true
	@echo "Reports saved to reports/"

gp: ## Git add + commit + push (m="message")
	@set -euo pipefail; \
	git add -A; \
	if git diff --cached --quiet; then \
		echo "No changes to commit"; \
		exit 0; \
	fi; \
	msg="$(m)"; \
	if [ -z "$$msg" ]; then \
		msg="Auto commit $$(date '+%Y-%m-%d %H:%M:%S') - $$(git diff --name-only --cached)"; \
	fi; \
	echo "Committing..."; \
	git commit -m "$$msg"; \
	echo "Pushing..."; \
	git push
