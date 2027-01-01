# llm-playground

FastAPI backend for GenAI and agentic workflows, managed with `uv` (Python 3.12+).

## Stack

- **API & Config:** FastAPI, Uvicorn, Pydantic Settings, `python-dotenv`, `httpx`
- **GenAI:** `openai`, `anthropic`, `google-genai`, `langchain`, `langchain-openai`, `langgraph`, `tiktoken`
- **Tooling:** `uv`, `pytest`, `ruff`

## Setup

1. Install dependencies:
   ```bash
   uv sync
   ```

2. Configure environment variables (either in `./.env` or workspace root `../.env`):
   ```bash
   cp .env.example .env
   ```
   Supported keys:
   - `OPENAI_API_KEY` or `kodekloud_openai_api_key`
   - `OPENAI_BASE_URL` or `base_url`
   - `DEFAULT_MODEL` (defaults to `gpt-4o-mini`)
   - `ANTHROPIC_API_KEY` (optional)
   - `GOOGLE_API_KEY` (optional)

## Run

```bash
uv run llm-playground
```

Or directly with Uvicorn:

```bash
uv run uvicorn llm_playground.main:app --reload
```

## Endpoints

- `GET /health` — Health check and non-secret LLM configuration status
- `GET /api/v1/models` — List available models from the configured provider
- `POST /api/v1/chat` — Send a prompt and receive a completion

## Docker (Pull & Plug)

### Option A: Single-Container Quick Start (SQLite on `/data`)
Run the router immediately with your `.env` or provider key:

```bash
docker build -t llm-smart-router:latest .
docker run -d --name llm-router -p 8000:8000 \
  --env-file .env \
  -v llmp-data:/data \
  llm-smart-router:latest
```

### Option B: Production Stack (PostgreSQL 16 + Redis 8 + Auto-Migrations)
1. Copy `.env.example` to `.env` and set your secrets (`POSTGRES_PASSWORD`, `MANAGEMENT_API_KEY`, `ENCRYPTION_KEY`, `KEY_HASH_PEPPER`, and `DATABASE_URL`).
2. Start the full stack:
   ```bash
   docker compose up -d --build
   ```
   Alembic migrations (`upgrade head`) run automatically, and the OpenAI-compatible gateway is ready at `http://localhost:8000/v1/chat/completions` (`GET /health`, `GET /ready`).
```

The compose file sets `REQUIRE_VIRTUAL_KEY=true`, `TRUST_USER_ID_HEADER=false`, and
`ALLOW_PRIVATE_BASE_URLS=false` — the posture the production validator enforces. Run a
single worker unless `REDIS_URL` is set, since the in-memory rate limiter, concurrency
bulkhead, and circuit breaker are per-process.

To build the image alone:

```bash
docker build -t llm-playground:latest .
```

## Test & Lint

```bash
uv run pytest
uv run ruff check .
```
