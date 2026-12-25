# Developer shortcuts. On Windows, run these from a shell that has `make`
# (Git Bash / WSL / chocolatey make). They are thin wrappers over the same
# commands documented in README.md.

.PHONY: help install dev test lint fmt evals bench demo-repo demo demo-media verify verify-venv clean

help:  ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

install:  ## Install the package (runtime only)
	pip install -e .

dev:  ## Install with dev + optional anthropic extras
	pip install -e ".[dev,anthropic]"

test:  ## Run the full test suite and eval tests
	pytest -q

lint:  ## Check style and correctness
	ruff check .

fmt:  ## Auto-fix lint issues
	ruff check . --fix

evals:  ## Run the eval gate (accuracy must be 100%)
	python evals/runner.py

bench:  ## Run the benchmark through the installed CLI
	cairn bench

verify:  ## Run lint, tests and the eval gate offline
	python scripts/verify.py

verify-venv:  ## Run the same checks in a temporary isolated venv
	python scripts/verify.py --venv

demo:  ## Investigate the bundled failed-workflow sample offline in Markdown
	python scripts/demo.py

demo-repo:  ## Replay the disk_full case offline against a kept demo repo
	rm -rf .demo-repo
	python -c "from pathlib import Path; from fixtures.demo_repo.build import build_demo_repo; build_demo_repo(Path('.demo-repo'))"
	cairn triage --replay evals/cassettes/disk_full.json --repo .demo-repo --fixture fixtures/telemetry/disk_full.json --memory-dir fixtures/memory --format markdown "Alert: ingest halted with write failures at 02:16. Investigate."

demo-media:  ## Regenerate ui/assets/cairn-demo.gif from the offline demo (needs Pillow)
	python scripts/build_demo_media.py

clean:  ## Remove caches, demo repo and build artifacts
	rm -rf .pytest_cache .ruff_cache .demo-repo build dist *.egg-info
	find . -type d -name __pycache__ -exec rm -rf {} +
