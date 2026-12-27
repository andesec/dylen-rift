SHELL := /usr/bin/env bash
.DEFAULT_GOAL := help

.PHONY: help setup dev run build bundle check test toolbox-image pull gp pr

help:
	@echo "Dylen Rift — available targets:"
	@echo "  make setup          Install UI packages and fetch Rust workspace crates"
	@echo "  make dev            Launch Dylen Rift desktop app in hot-reload dev mode"
	@echo "  make run            Build UI and launch the native desktop app (no dev server)"
	@echo "  make build          Build production UI bundle and Rust workspace"
	@echo "  make bundle         Build native desktop installers (.app/.dmg/.deb/.msi)"
	@echo "  make check          Run TypeScript, Rust, and static UI/doc hygiene checks"
	@echo "  make test           Run focused high-risk AI, security, storage, skills & runner tests"
	@echo "  make toolbox-image  Pre-build the local container toolbox image (optional)"
	@echo ""
	@echo "Git helpers:"
	@echo "  make pull"
	@echo "  make gp m=\"commit message\""
	@echo "  make pr b=<base-branch> [t=\"PR title\"] [c=1] [merge=1]"

# Install frontend dependencies and fetch Rust workspace crates.
setup:
	npm --prefix ui install
	cargo fetch

# Launch Dylen Rift desktop app with Vite HMR (uses port 1420 if free, otherwise any available port).
dev:
	@set -euo pipefail; \
	if [ ! -d ui/node_modules ]; then \
		echo "Installing UI dependencies first (make setup)..."; \
		npm --prefix ui install; \
	fi; \
	port=$$(python3 -c $$'import socket\ns=socket.socket()\ntry:\n s.bind(("127.0.0.1",1420)); print(1420)\nexcept OSError:\n s.bind(("127.0.0.1",0)); print(s.getsockname()[1])\ns.close()'); \
	echo "Starting UI dev server on http://localhost:$$port ..."; \
	npm --prefix ui run dev -- --port "$$port" --strictPort & \
	vite_pid=$$!; \
	trap 'kill $$vite_pid 2>/dev/null || true' EXIT INT TERM; \
	for i in $$(seq 1 40); do \
		if ! kill -0 $$vite_pid 2>/dev/null; then \
			echo "Vite dev server exited early (see error above)."; \
			exit 1; \
		fi; \
		if curl -fsS "http://localhost:$$port" >/dev/null 2>&1; then \
			break; \
		fi; \
		sleep 0.25; \
	done; \
	if [ "$$port" = "1420" ]; then \
		cargo run -p app-tauri; \
	else \
		TAURI_CONFIG="{\"build\":{\"devUrl\":\"http://localhost:$$port\"}}" cargo run -p app-tauri; \
	fi

# Build the frontend and launch the native desktop app directly with embedded assets.
run:
	npm --prefix ui run build
	cargo run -p app-tauri --features custom-protocol

# Build production UI bundle and compile all Rust workspace crates.
build:
	npm --prefix ui run build
	cargo build --workspace --release

# Build distributable native desktop packages via cargo-tauri.
bundle:
	@if ! cargo tauri --version >/dev/null 2>&1; then \
		echo "cargo-tauri is not installed. Install it once with:"; \
		echo "  cargo install tauri-cli --locked"; \
		exit 1; \
	fi
	cd crates/app-tauri && cargo tauri build

# Run fast compile, typecheck, and static styling/doc hygiene checks.
check:
	npm --prefix ui run typecheck
	cargo check --workspace
	@! grep -rnE "style=|rgba\(|hsla\(|opacity|blur\(|color-mix\(|oklch\(" ui/src/ --exclude=tokens.css || (echo "Forbidden styling or inline style found in ui/src/" && exit 1)
	@! grep -rnE "TODO/|agent/|technical_architecture_spec\.md" README.md project-index.md docs/ || (echo "Private planning/research link found in public docs" && exit 1)

# Run focused high-risk deterministic tests (no live containers or external network calls).
test:
	cargo test -p core-ai -p core-orchestrator -p core-security -p core-storage -p core-skills -p rift-runner

# Optionally pre-build the local security toolbox container image (also built automatically on first start).
toolbox-image:
	docker build -f containers/toolbox-base/Dockerfile -t dylen-rift-toolbox:phase1 .

# Pull using a merge so divergent branches need no pull.rebase configuration.
# On conflicts, leave the merge in progress for the caller to resolve.
pull:
	@git pull --no-rebase || { \
		status=$$?; \
		if git rev-parse --verify -q MERGE_HEAD >/dev/null; then \
			echo "Merge conflicts need your attention."; \
			echo "Resolve the files, then run: git add <files> && git commit"; \
			echo "To cancel the merge, run: git merge --abort"; \
		fi; \
		exit $$status; \
	}

# Stage all changes, commit them, and push the current branch.
# Usage: make gp m="Commit message"
gp:
	@set -euo pipefail; \
	git add -A; \
	if git diff --cached --quiet; then \
		echo "No changes to commit"; \
		exit 0; \
	fi; \
	msg="$(m)"; \
	if [ -z "$$msg" ]; then \
		files=$$(git diff --name-only --cached | awk 'NR>1{printf ", "} {printf "%s", $$0}'); \
		msg="Auto commit $$(date '+%Y-%m-%d %H:%M:%S') - $$files"; \
	fi; \
	echo "Committing..."; \
	git commit -m "$$msg"; \
	echo "Pushing..."; \
	git push

# Create a PR from the current branch to the specified base branch.
# Usage: make pr b=main
#        make pr b=main t="My PR title"
#        make pr b=main merge=1
#        make pr b=main c=1  # commit and push first (runs make gp)
pr:
	@set -euo pipefail; \
	if [ "$(c)" = "1" ]; then \
		echo "Committing and pushing before creating PR..."; \
		$(MAKE) gp; \
	fi; \
	branch="$(b)"; \
	if [ -z "$$branch" ]; then \
		echo "Usage: make pr b=<branch> [t=\"PR title\"] [merge=1] [c=1]"; \
		echo "Example: make pr b=main"; \
		exit 1; \
	fi; \
	current=$$(git rev-parse --abbrev-ref HEAD); \
	if [ "$$current" = "$$branch" ]; then \
		echo "Error: current branch is already '$$branch'"; \
		exit 1; \
	fi; \
	if ! command -v gh >/dev/null 2>&1; then \
		echo "Error: GitHub CLI (gh) is not installed. See https://cli.github.com"; \
		exit 1; \
	fi; \
	echo "Creating PR from '$$current' -> '$$branch'..."; \
	title="$(t)"; \
	if [ -n "$$title" ]; then \
		pr_url=$$(gh pr create --base "$$branch" --head "$$current" --title "$$title" --body ""); \
	else \
		echo "Trying --fill (requires unique commits on this branch)..."; \
		pr_url=$$(gh pr create --base "$$branch" --head "$$current" --fill 2>&1) || { \
			echo "--fill failed, using branch name as title..."; \
			fallback_title=$$(echo "$$current" | tr '_/-' '   ' | awk '{print toupper(substr($$0,1,1)) substr($$0,2)}'); \
			pr_url=$$(gh pr create --base "$$branch" --head "$$current" --title "$$fallback_title" --body ""); \
		}; \
	fi; \
	echo "$$pr_url"; \
	if [ "$(merge)" = "1" ]; then \
		echo "Checking for conflicts..."; \
		mergeable=$$(gh pr view "$$pr_url" --json mergeable --jq .mergeable 2>/dev/null || echo "UNKNOWN"); \
		if [ "$$mergeable" = "UNKNOWN" ]; then \
			echo "Mergeability still being computed, waiting..."; \
			sleep 3; \
			mergeable=$$(gh pr view "$$pr_url" --json mergeable --jq .mergeable 2>/dev/null || echo "UNKNOWN"); \
		fi; \
		if [ "$$mergeable" = "CONFLICTING" ]; then \
			echo "Conflicts detected; auto-merge skipped. Resolve conflicts manually, then run:"; \
			echo "   gh pr merge --auto --squash $$pr_url"; \
		else \
			echo "No conflicts. Enabling auto-merge (squash)..."; \
			gh pr merge --auto --squash "$$pr_url"; \
		fi; \
	fi
