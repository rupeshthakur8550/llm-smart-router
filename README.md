# llm-smart-router (`llm-playground`)

Production-hardened, multi-provider **LLM Gateway, Smart Router & Governance Control Plane** built with FastAPI, PostgreSQL, Redis, and `uv` (Python 3.12+).

## Key Capabilities

- **Virtual Keys & Hard Budget Caps:** Issue revocable, rotatable `llmp_...` virtual keys with atomic micro-USD and token reservations, RPM/TPM token buckets, and concurrency bulkheads—keeping real provider keys encrypted at rest.
- **29 Provider Catalog & Unified OpenAI API:** Register connections once, discover and verify models, and serve unified `/v1/chat/completions` (sync + SSE streaming) and `/v1/embeddings` endpoints.
- **Smart Routing (`model="auto"`):** Cascaded `L0 -> L1` `QueryAnalyzer` (zero-LLM-cost intent/complexity/PII/injection/tool detection + optional ONNX CPU backend), two-stage eligibility + weighted `Q/C/L/R/F` ranking, bounded pre-stream fallback, and explainability headers (`X-Routed-Model`, `X-Route-Reason`).
- **Adaptive & Premium Optimization (P5–P6):** `intelligence_policy` (`off` / `standard` / `compress`) with protected lossless prompt compression, plus opt-in policy-aware `SemanticResponseCache`, deterministic `validate_and_rerank_candidates`, and bounded `ContextualBanditRouter`.
- **Observability & Safety:** SSRF DNS-pinned transport, streaming idle/buffer bounds, and failure-isolated low-cardinality OpenTelemetry metrics & tracing.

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

- `GET /health` — Liveness & non-secret configuration status
- `GET /ready` — Readiness probe (PostgreSQL schema revision + Redis ping)
- `POST /v1/chat/completions` — OpenAI-compatible chat completions (sync & streaming, `model="auto"` smart routing)
- `POST /v1/embeddings` — OpenAI-compatible embeddings with batch & budget enforcement
- `POST /api/v1/connections` / `POST /api/v1/connections/{id}/sync` / `POST /api/v1/connections/{id}/models/test` — Provider connection, discovery, and verification (`X-Admin-Key`)
- `POST /api/v1/keys` — Virtual key issuance, rotation, revocation, and usage accounting (`X-Admin-Key`)

## Docker (Pull & Plug)

Default local/compose image name: **`llm-bifrost:latest`** (override via `LLMP_IMAGE` in `.env` or environment when pulling from a registry, e.g. `LLMP_IMAGE=ghcr.io/<org>/llm-bifrost:latest`).

The built-in **LLM-Bifröst Admin Dashboard** (callers, Langfuse trace explorer, routing simulator, billing, providers, and audit log) is bundled directly inside the Docker image and served at `http://localhost:8000/dashboard/`.

### Option A: Single-Container Quick Start (SQLite on `/data`)
Run the router immediately with your `.env` or provider key:

```bash
docker build -t llm-bifrost:latest .
docker run -d --name llm-bifrost -p 8000:8000 \
  --env-file .env \
  -v llmp-data:/data \
  llm-bifrost:latest
```

### Option B: Production Stack (PostgreSQL 16 + Redis 8 + Auto-Migrations)
1. Copy `.env.example` to `.env` and set your secrets (`POSTGRES_PASSWORD`, `MANAGEMENT_API_KEY`, `ENCRYPTION_KEY`, `KEY_HASH_PEPPER`, and `DATABASE_URL`). Optionally set `LLMP_IMAGE=llm-bifrost:latest` (default).
2. Start the full stack:
   ```bash
   docker compose up -d --build
   ```
   Alembic migrations (`upgrade head`) run automatically on the `llm-bifrost:latest` image, the OpenAI-compatible gateway is ready at `http://localhost:8000/v1/chat/completions`, and the Admin Dashboard is live at `http://localhost:8000/dashboard/`.

The compose file sets `REQUIRE_VIRTUAL_KEY=true`, `TRUST_USER_ID_HEADER=false`, and
`ALLOW_PRIVATE_BASE_URLS=false` — the posture the production validator enforces. Run a
single worker unless `REDIS_URL` is set, since the in-memory rate limiter, concurrency
bulkhead, and circuit breaker are per-process.

## Test & Lint

```bash
make check
```
(`uv run ruff check .`, `uv run ruff format --check .`, and `uv run pytest` — `190` tests).
