UV         ?= uv
HOST       ?= 0.0.0.0
PORT       ?= 8000
APP_MODULE := llm_playground.main:app
PROMPT     ?= Hello! Say hi in one sentence.

.DEFAULT_GOAL := help

.PHONY: help setup run dev test lint format format-check check health models chat clean clean-all

# ─── Help ─────────────────────────────────────────────────────────────────────
# Lists all available Make targets.
help:
	@echo "llm-playground Makefile targets:"
	@echo "  make setup      Sync dependencies with uv"
	@echo "  make dev        Run FastAPI server with auto-reload"
	@echo "  make run        Run FastAPI server without reload"
	@echo "  make test       Run pytest test suite"
	@echo "  make lint       Run ruff linter"
	@echo "  make format     Auto-fix lint issues and format code with ruff"
	@echo "  make check      Run lint + test"
	@echo "  make health     Check GET /health on localhost:$(PORT)"
	@echo "  make models     Check GET /api/v1/models on localhost:$(PORT)"
	@echo "  make chat       Send a test prompt to POST /api/v1/chat"
	@echo "  make clean      Remove caches and build artifacts"
	@echo "  make clean-all  Remove caches, build artifacts, and .venv"

# ─── Setup ────────────────────────────────────────────────────────────────────
# Install / sync Python 3.12 environment and dependencies from uv.lock.
setup:
	$(UV) sync

# ─── Local Development Server ─────────────────────────────────────────────────
# Start FastAPI with hot-reload on $(HOST):$(PORT).
dev:
	$(UV) run uvicorn $(APP_MODULE) --host $(HOST) --port $(PORT) --reload

# Start FastAPI without reload.
run:
	$(UV) run uvicorn $(APP_MODULE) --host $(HOST) --port $(PORT)

# ─── Testing & Code Quality ───────────────────────────────────────────────────
# Run pytest suite.
test:
	$(UV) run pytest

# Run ruff linter.
lint:
	$(UV) run ruff check .

# Auto-fix safe lint issues and format code with ruff.
format:
	$(UV) run ruff check --fix .
	$(UV) run ruff format .

# Verify formatting without modifying files.
format-check:
	$(UV) run ruff format --check .

# Run full quality gate (lint + format-check + test).
check: lint format-check test

# ─── Local API Smoke Checks ───────────────────────────────────────────────────
# Verify the running server is healthy and LLM config is loaded.
health:
	@curl -fsS http://localhost:$(PORT)/health | $(UV) run python -m json.tool

# List available models from the configured OpenAI-compatible provider.
models:
	@curl -fsS http://localhost:$(PORT)/api/v1/models | $(UV) run python -m json.tool

# Send a quick test prompt to /api/v1/chat.
# Usage: make chat PROMPT="Explain FastAPI in one line"
chat:
	@curl -fsS -X POST http://localhost:$(PORT)/api/v1/chat \
		-H "Content-Type: application/json" \
		-d '{"prompt":"$(PROMPT)"}' | $(UV) run python -m json.tool

# ─── Cleanup ──────────────────────────────────────────────────────────────────
# Remove Python, pytest, ruff caches and build artifacts.
clean:
	rm -rf .pytest_cache .ruff_cache build dist
	find . -type d -name "__pycache__" -exec rm -rf {} +

# Remove everything including .venv.
clean-all: clean
	rm -rf .venv
