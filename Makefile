SHELL := /usr/bin/env bash
.DEFAULT_GOAL := help

.PHONY: help pull gp pr

help:
	@echo "Available targets:"
	@echo "  make pull"
	@echo "  make gp m=\"commit message\""
	@echo "  make pr b=<base-branch> [t=\"PR title\"] [c=1] [merge=1]"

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
