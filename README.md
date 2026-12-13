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

## Docker (production-safe)

The image defaults to `ENVIRONMENT=production`, runs as a non-root user, keeps the SQLite
database on the `/data` volume, and never enables auto-reload. Production mode refuses to
start unless the security-critical secrets are set.

```bash
# 1. Generate secrets (keep them out of git)
export MANAGEMENT_API_KEY=$(python -c "import secrets;print(secrets.token_urlsafe(32))")
export ENCRYPTION_KEY=$(python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())")
export KEY_HASH_PEPPER=$(python -c "import secrets;print(secrets.token_urlsafe(32))")

# 2. Build and run (app + Redis for multi-worker-safe limits)
docker compose up --build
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
