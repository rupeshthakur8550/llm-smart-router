# System Design — `llm-playground`

**`llm-playground`** is a FastAPI gateway for saved provider connections, model discovery, virtual keys, and OpenAI-compatible chat and embeddings. It runs on Python 3.12+ with `uv`.

> **State as of 2026-12-13:** functional local prototype, with 83 passing local tests at the last check. This document describes the code that exists and identifies material gaps. See the [interactive Graphify code graph](graphify-out/graph.html), [codebase and state map](docs/codebase-state-graph.md), and [Production Router Specification](docs/production-router-spec.md). The Graphify graph contains 919 nodes and 2,431 edges from 63 code files; it is a static code map, not runtime proof.

The catalog lists **29 provider configurations**. Three adapter families are implemented: OpenAI-compatible, native Anthropic, and Gemini. A catalog entry alone does not prove that every provider or feature works end to end. Saved provider credentials are encrypted, while virtual keys (`llmp_...`) provide policy, limits, rotation, and usage accounting. `model="auto"` uses a local classifier and candidate scorer; the routing computation has no LLM call, but provider inference and prompt-policy injection still consume tokens.

---

## 1. High-Level Architecture

```mermaid
flowchart LR
    Client[Client] --> MW[Body size and request context middleware]
    MW --> Mgmt[Management routers]
    MW --> Gateway[Chat and embeddings router]
    Mgmt --> Auth[Management principal and role checks]
    Mgmt --> ConnSvc[ConnectionService]
    Mgmt --> Gov[GovernanceService]
    Gateway --> Intent[Prompt guard, intent and prompt policy]
    Gateway --> Inf[InferenceService]
    Gateway --> Gov
    Gateway --> Limits[Rate, concurrency, cache and circuit controls]
    Inf --> Factory[Provider adapter factory]
    ConnSvc --> Factory
    Factory --> OAI[OpenAI-compatible adapter]
    Factory --> ANT[Anthropic adapter]
    Factory --> GEM[Gemini adapter]
    OAI --> Ext[Configured providers]
    ANT --> Ext
    GEM --> Ext
    Gov <--> DAO[ConnectionDAO and SQLite]
    ConnSvc <--> DAO
    Inf <--> DAO
    Limits --> Redis[Optional Redis]
```

---

## 2. Layered Backend Structure

```text
src/llm_playground/
├── main.py                          # FastAPI app, middleware & router registration
├── config.py                        # Pydantic Settings (.env resolution & runtime flags)
├── routers/                         # HTTP layer (thin routes + Depends)
│   ├── deps.py                      # DI singletons & Annotated dependencies
│   ├── providers.py                 # GET /api/v1/providers
│   ├── connections.py               # /api/v1/connections/* (CRUD, validate, sync, model test)
│   ├── models.py                    # GET /api/v1/models & /api/v1/models/summary
│   ├── keys.py                      # /api/v1/keys/* (issue, usage, rotate, revoke, revoke-requests, review)
│   ├── tenants.py                   # /api/v1/tenants/* (orgs & projects)
│   ├── audit.py                     # GET /api/v1/audit-events
│   └── completions.py               # POST /v1/chat/completions & /v1/embeddings
├── services/                        # Business logic
│   ├── connection_service.py        # Connection lifecycle, model discovery & verification
│   ├── governance_service.py        # Virtual key auth, hard cutoffs, usage accounting
│   └── inference_service.py         # Model resolution, 'auto' routing & inference
├── middleware/
│   ├── request_id.py                # X-Request-ID correlation & latency logging
│   └── body_limit.py                # Pre-JSON 413 payload size guard (2 MB default)
├── api/                             # External LLM integrations
│   ├── providers.json               # Master 29-provider catalog (data-driven)
│   ├── registry.py                  # Loads PROVIDER_REGISTRY from providers.json
│   ├── base.py                      # BaseLLMProvider ABC & normalized results
│   ├── capabilities.py              # Normalized ModelCapabilities registry (chat/vision/tools/scores)
│   ├── factory.py                   # Instantiates adapter by adapter_type
│   └── clients/                     # openai_compatible.py, anthropic.py, gemini.py
├── prompts/                         # Prompt Policy & Role Engine
│   ├── profiles.json                # 10 curated trusted role profiles & output caps
│   ├── registry.py                  # Loads PROMPT_PROFILES from profiles.json
│   └── composer.py                  # Dynamic layered prompt composition (raw/concise/role_concise)
├── helpers/                         # Shared security, rate-limiting, caching & resilience
│   ├── security.py                  # Fernet cipher, masking, SSRF guard, HMAC-SHA256 llmp_ hashing
│   ├── auth.py                      # RequestPrincipal & management-plane authentication
│   ├── rate_limiter.py              # Thread-safe RPM & TPM TokenBucketLimiter
│   ├── pricing.py                   # Versioned micro-USD model pricing registry
│   ├── concurrency.py               # Bulkhead ConcurrencyLimiter (global & per-key)
│   ├── circuit_breaker.py           # ProviderCircuitBreaker (CLOSED / OPEN / HALF_OPEN)
│   ├── observability.py             # Structured JSON logs, OpenTelemetry (SigNoz/OTLP) & Langfuse
│   ├── query_router.py              # RequestIntent (task + role + tier), capability ranking & guards
│   ├── semantic_router.py           # LocalSemanticClassifier (n-gram cosine similarity, $0 cost)
│   ├── redis_state.py               # Redis Lua token bucket, ZSET permits, circuit breaker & cache
│   ├── prompt_guard.py              # Spam-padding, token estimation & embeddings bounds
│   └── response_cache.py            # Bounded LRU + TTL cache (tenant-isolated, 0 tokens on HIT)
├── db/
│   └── database.py                  # SQLite connection, WAL mode, schema & provider seeding
├── dao/
│   ├── base.py                      # ConnectionDAO protocol, dataclasses & InMemoryDAO
│   └── sqlite_dao.py                # SqliteDAO parameterized SQL queries
└── schemas/                         # Pydantic v2 request/response contracts
    ├── completions.py               # Chat completion & embedding schemas
    ├── connections.py               # Connection create/update/validate/sync schemas
    ├── keys.py                      # Virtual key, usage, rotate & revocation schemas
    ├── models.py                    # Model & summary response schemas
    ├── providers.py                 # Provider catalog response schemas
    └── tenants.py                   # Tenant & project schemas
```

---

## 3. Database Design (SQLite)

`db/database.py` initializes **10 tables** with `PRAGMA foreign_keys = ON` and `PRAGMA journal_mode = WAL`, seeding `default` tenant/project and `llm_providers` on startup from `api/providers.json`.

```mermaid
erDiagram
    tenants ||--o{ projects : "tenant_id (CASCADE)"
    tenants ||--o{ llm_connections : "tenant_id"
    tenants ||--o{ virtual_keys : "tenant_id"
    projects ||--o{ virtual_keys : "project_id"
    llm_providers ||--o{ llm_connections : "provider_id"
    llm_connections ||--o{ llm_models : "connection_id (CASCADE)"
    virtual_keys ||--o{ usage_logs : "virtual_key_id (CASCADE)"
    virtual_keys ||--o{ usage_reservations : "virtual_key_id (CASCADE)"
    virtual_keys ||--o{ revocation_requests : "virtual_key_id (CASCADE)"

    tenants {
        TEXT id PK
        TEXT name
        INTEGER is_active
        TEXT created_at
    }

    projects {
        TEXT id PK
        TEXT tenant_id FK
        TEXT name
        INTEGER is_active
        TEXT created_at
    }

    llm_providers {
        TEXT id PK
        TEXT name
        TEXT provider_code UK
        TEXT adapter_type
        TEXT default_base_url
        TEXT auth_type
        TEXT discovery_strategy
        TEXT config_schema
        INTEGER is_active
    }

    llm_connections {
        TEXT id PK
        TEXT tenant_id FK
        TEXT provider_id FK
        TEXT provider_code
        TEXT connection_name
        TEXT base_url
        TEXT encrypted_api_key
        TEXT masked_api_key
        TEXT additional_config
        TEXT connection_status
        TEXT last_verified_at
    }

    llm_models {
        TEXT id PK
        TEXT connection_id FK
        TEXT model_id
        TEXT display_name
        TEXT access_status
        INTEGER is_enabled
        INTEGER last_test_latency_ms
        TEXT last_tested_at
        TEXT last_synced_at
    }

    virtual_keys {
        TEXT id PK
        TEXT tenant_id FK
        TEXT project_id FK
        TEXT owner_user_id
        TEXT name
        TEXT key_prefix
        TEXT key_hash UK
        TEXT previous_key_hash
        TEXT previous_key_expires_at
        TEXT allowed_models
        INTEGER max_tokens_budget
        INTEGER tokens_used
        INTEGER reserved_tokens
        INTEGER max_cost_micro_usd
        INTEGER cost_used_micro_usd
        INTEGER reserved_cost_micro_usd
        INTEGER rpm_limit
        INTEGER tpm_limit
        INTEGER burst_capacity
        INTEGER max_concurrent_requests
        INTEGER max_input_tokens
        INTEGER max_output_tokens
        INTEGER per_user_rpm_limit
        INTEGER per_user_token_budget
        TEXT prompt_policy
        INTEGER is_active
        TEXT expires_at
        TEXT revoked_at
    }

    usage_reservations {
        TEXT id PK
        TEXT request_id UK
        TEXT virtual_key_id FK
        TEXT user_id
        INTEGER reserved_micro_usd
        INTEGER reserved_tokens
        TEXT status
        TEXT created_at
        TEXT expires_at
    }

    usage_logs {
        TEXT id PK
        TEXT request_id
        TEXT tenant_id
        TEXT project_id
        TEXT virtual_key_id FK
        TEXT user_id
        TEXT model
        TEXT connection_id
        TEXT provider_code
        INTEGER prompt_tokens
        INTEGER completion_tokens
        INTEGER total_tokens
        INTEGER reserved_cost_micro_usd
        INTEGER actual_cost_micro_usd
        TEXT price_version
        TEXT status
    }

    revocation_requests {
        TEXT id PK
        TEXT virtual_key_id FK
        TEXT requested_by
        TEXT reason
        TEXT status
        TEXT reviewed_by
        TEXT review_notes
        TEXT created_at
        TEXT reviewed_at
    }

    audit_events {
        TEXT id PK
        TEXT tenant_id
        TEXT actor_id
        TEXT action
        TEXT resource_type
        TEXT resource_id
        TEXT before_state
        TEXT after_state
        TEXT request_id
        TEXT created_at
    }
```

- `llm_models` enforces `UNIQUE (connection_id, model_id)` so repeated `/sync` calls upsert cleanly without duplicating rows or wiping `access_status`.

---

## 4. Request Lifecycle & Guardrails

### A. Pre-Flight & Post-Flight Lifecycle (`POST /v1/chat/completions`, `POST /v1/embeddings`)
1. **Identity and input:** The inference route authenticates a virtual key when configured, derives its tenant and project, validates prompt or embedding input, and applies a trusted prompt profile where requested. Development defaults permit inference without a virtual key and trust caller user IDs; `ENVIRONMENT=production` rejects those settings at startup.
2. **Chat route:** `classify_query_intent()` supplies a task, role, and tier. For saved connections, `model="auto"` filters to enabled, `VERIFIED` chat models within the tenant, optional connection, model allowlist, and provider allowlist. If saved connections exist but no model qualifies, it returns `503` before an upstream call. With no saved connection it can use the configured `.env` provider; that bootstrap path has no saved verification record.
3. **Policy and reservation:** The route is resolved once and reused by policy, cache, execution, and streaming. An explicit model that no saved connection serves returns `404` instead of falling back to another provider. The budget reservation is taken before RPM/TPM buckets, so a budget refusal does not consume rate-limit tokens. Unknown model pricing can fall back to an estimate.
4. **Soft budgets:** Token, USD, and per-user token budgets admit a request while any headroom remains (`used + in-flight reservations < budget`). An admitted request always runs to completion and settles its real usage, even if that overruns the budget. The next request returns `429` with a "contact your administrator to reset usage" message. Once 10% or less of a budget is left (key-wide or per-user), only one request may be in flight: whichever reserves first runs to completion, and concurrent requests get `429` with `Retry-After: 5` and a "only one session can run at a time" message. Overrun is therefore bounded by a single request. `POST /api/v1/keys/{id}/reset-usage` (audited) clears key-wide and per-user usage.
5. **Non-streaming execution:** A deterministic cache lookup precedes the concurrency permit and provider call. Cache hits release the reservation. On a miss, the adapter is called behind a per-provider-connection circuit breaker, and usage is settled with the real provider code. Any exit, including a client disconnect (`CancelledError`), releases the reservation.
6. **Streaming execution:** Target resolution happens before the response starts, so `403`/`404`/`503` are real HTTP statuses. The stream uses the same circuit breaker. Provider errors and the 120-second timeout emit an SSE error event and are logged as `error`/`timeout`. Output tokens are still estimated from SSE characters.
7. **Reservation recovery & memory bounds:** Reservations expire after 300 seconds. A background sweeper (every 60 seconds) returns budget held by requests that died without settling, prunes terminal reservation rows older than 24 hours, and drops rate-limiter buckets idle over an hour. Settle and release only return a reservation that is still `PENDING`, so an expired reservation is never returned twice. The response cache is a bounded LRU; `usage_logs` and `audit_events` are retained records (no auto-deletion).
8. **Embeddings:** The route checks the provider allowlist, key limits, and input bounds, then calls an adapter. It does not use the same `VERIFIED` model eligibility filter as auto chat.
9. **Event loop:** SQLite work on the inference path runs via `asyncio.to_thread`, and management routes without upstream calls are sync handlers in FastAPI's threadpool. The Redis-backed helpers use the synchronous `redis` client, but every Redis call on the request path is dispatched off the event loop (governance limiter/cache/circuit via `to_thread`; the distributed concurrency acquire/release and cache write likewise), so no Redis round-trip blocks the loop. The ceiling is now the threadpool size, not the loop; native `redis.asyncio` remains a later option.

The target is one immutable route decision shared by policy, cache, execution, streaming, and settlement, with mandatory bounded reservations and normalized provider usage. See [Production Router Specification](docs/production-router-spec.md) for the acceptance criteria.

### B. Two-Level Model Verification
- **Level 1 (`POST /api/v1/connections/validate`, `/sync`):** Validates credentials and fetches discovered models (`DISCOVERED`).
- **Level 2 (`POST /api/v1/connections/{id}/models/test`):** Executes a minimal 1-token probe and sets `access_status` (`VERIFIED`, `ACCESS_DENIED`, `QUOTA_EXCEEDED`, `RATE_LIMITED`, `UNAVAILABLE`).

Discovery does not prove access, and a successful one-token probe does not prove task quality or feature support. Verification currently has no expiry or credential-version invalidation. Model ranking relies on name-based heuristics and a static capability catalog rather than measured task benchmarks. The app does not provide live web retrieval.

---

## 5. API Endpoints

| Group | Method & Path | Purpose |
| --- | --- | --- |
| **Health** | `GET /health` | Non-secret health & `.env` configuration status |
| **Providers** | `GET /api/v1/providers` | List all 29 providers (`?category=cloud\|enterprise\|self_hosted`) |
| **Connections** | `POST /api/v1/connections/validate` | Validate unsaved credentials & base URL |
| | `POST /api/v1/connections` | Save connection (encrypts key, optional auto-sync) |
| | `GET /api/v1/connections` | List connections (masked keys only) |
| | `GET /api/v1/connections/{id}` | Connection details |
| | `PATCH /api/v1/connections/{id}` | Update connection config or key |
| | `DELETE /api/v1/connections/{id}` | Delete connection and cascade models |
| | `POST /api/v1/connections/{id}/sync` | Refresh discovered models |
| | `GET /api/v1/connections/{id}/models` | List models for a connection |
| | `POST /api/v1/connections/{id}/models/test` | Probe actual model execution access |
| **Models** | `GET /api/v1/models` | List all discovered models |
| | `GET /api/v1/models/summary` | Dynamic provider & verification counts |
| **Tenancy** | `POST /api/v1/tenants`, `GET /api/v1/tenants` | Create/list organizations (tenants) |
| | `POST /api/v1/tenants/{id}/projects`, `GET /api/v1/tenants/{id}/projects` | Create/list projects inside a tenant |
| **Audit** | `GET /api/v1/audit-events` | Append-only management-plane audit trail (`?tenant_id=...`) |
| **Virtual Keys** | `POST /api/v1/keys` | Issue `llmp_...` key with budgets & rate limits |
| | `GET /api/v1/keys` | List virtual keys (masked prefixes only) |
| | `GET /api/v1/keys/{id}` | Virtual key details & usage totals |
| | `GET /api/v1/keys/{id}/usage` | Per-key and per-user usage breakdown |
| | `POST /api/v1/keys/{id}/rotate` | Rotate key (immediate or graceful with `grace_seconds`) |
| | `POST /api/v1/keys/{id}/revoke` | Immediate kill-switch for compromised keys |
| | `POST /api/v1/keys/{id}/reset-usage` | Admin reset of consumed tokens/cost after a soft budget is used up |
| | `POST /api/v1/keys/{id}/revoke-requests` | Submit revocation request with reason for admin review |
| | `GET /api/v1/keys/revoke-requests` | Admin list revocation requests (`?status=pending\|approved\|rejected`) |
| | `POST /api/v1/keys/revoke-requests/{id}/review` | Admin approve (revokes key) or reject revocation request |
| **Inference** | `POST /v1/chat/completions` | Unified chat completions (SSE streaming, `model="auto"`, `X-Cache` / `X-Routed-*` headers) |
| | `POST /v1/embeddings` | Unified embeddings endpoint |

---

## 6. Security Controls

- **Management vs. Inference Plane Separation:** `/api/v1/*` management routes derive a `RequestPrincipal` from the platform `MANAGEMENT_API_KEY` or a configured `TENANT_MANAGEMENT_KEYS` entry. Route-level permissions distinguish platform admin, tenant admin, developer, and auditor, but the current credential source issues only the first two roles. Without configured management credentials, local development grants a platform admin principal. `/v1/*` inference routes use `Bearer llmp_...` virtual keys when required.
- **Upstream Keys Encrypted at Rest:** `CredentialCipher` (Fernet) encrypts provider keys in `llm_connections.encrypted_api_key`; GET endpoints only return `masked_api_key`. With no `ENCRYPTION_KEY`, a **stable** dev key is derived (logged as insecure) instead of a random per-process key, so stored credentials stay decryptable; production requires a real `ENCRYPTION_KEY`.
- **Virtual Keys Peppered & Hashed at Rest:** `virtual_keys.key_hash` stores `HMAC-SHA256(KEY_HASH_PEPPER, raw_key)` digests; plaintext `llmp_...` is returned once on creation/rotation.
- **Audit Trail & Redaction:** Management mutations are recorded in `audit_events` with actor and request context; revocation approval commits its review, key change, and audit record atomically. Denied management actions (401/403, and denied mutations that return 404 to hide existence) are recorded via a `management.access_denied` audit event, without logging the admin key.
- **Cross-Tenant Cache Isolation:** `TTLCache` keys include `tenant_id`, `project_id`, and `connection_id`, and only cache `temperature <= 0.01`.
- **Provider URL Guard:** `validate_base_url()` checks scheme, embedded credentials, and resolved addresses; private addresses are blocked when `ALLOW_PRIVATE_BASE_URLS=false`. Development defaults permit private URLs. The guard **fails closed** on DNS resolution failure; `assert_public_egress()` re-checks before each call; and `build_pinned_http_client()` resolves once, verifies every address is public, and **pins the connection to that IP** (TCP→IP, TLS SNI/cert→hostname) with **redirects disabled**, closing the TOCTOU window and redirect-based SSRF. The pinned client uses `httpx2` (the HTTP library the OpenAI and Anthropic SDKs require); live-verified that both SDKs route through it and TLS verifies against the hostname. Pinning engages only when `ALLOW_PRIVATE_BASE_URLS=false`.
- **Error and Retry Behavior:** Provider adapters map known SDK errors. Inference-plane responses (HTTP and SSE) return a generic `safe_detail` per error class; the raw upstream string is logged server-side only, never returned (CWE-209). Retry and timeout behavior is not yet one consistent gateway policy across adapters and streaming.
- **Prompt Trust Model:** Trust is based on provenance, not OpenAI role name: gateway policy and application-controlled system prompts are trusted; all caller-supplied messages (including caller-sent `role: system`), RAG documents, and tool outputs are untrusted.

---

## 7. Production Scale-Up Path

| Component | Current (Local / Single-Node) | Production Target |
| --- | --- | --- |
| **Database** | SQLite (`Database` + `SqliteDAO`) | PostgreSQL + SQLAlchemy Async + Alembic |
| **RPM / TPM Limiter** | In-memory or `RedisTokenBucketLimiter` (Lua, via `REDIS_URL`) | Redis Lua token bucket (multi-worker safe) |
| **Concurrency / Circuit Breaker** | In-memory or `RedisConcurrencyLimiter` (ZSET leases) & `RedisCircuitBreaker` | Redis distributed permits & shared health state |
| **Response Cache** | Local bounded LRU or `RedisTTLCache` (tenant-isolated) | Redis shared cache (with tenant isolation) |
| **Management Auth** | Platform and tenant `X-Admin-Key`; role permission checks | Managed OIDC/JWT identity that issues all roles, plus denied-action audit |
| **Key Encryption & Secrets** | Fernet (`ENCRYPTION_KEY`) + `.env` | Azure Key Vault / AWS KMS envelope encryption + Secret Manager |
| **Observability** | Structured JSON logs + `X-Request-ID` + `X-Trace-ID` + OTel (`OTEL_EXPORTER_OTLP_ENDPOINT` for SigNoz) + Langfuse | Multi-region OTel collector + dashboards |
| **Query Router (`auto`)** | Local classifier, name heuristics, capability catalog (unmeasured model scores) | One route decision; versioned task evaluations and measured quality, cost, and latency ranking |
| **Enterprise Adapters** | `azure`, `bedrock`, `vertex` in registry | Native Azure OpenAI, Bedrock, Vertex AI clients |

The remaining work is staged in [Production Router Specification](docs/production-router-spec.md): finish P0 identity, audit, and provider safety; unify routing and verification in P1; make accounting and streaming correct in P2; measure model ranking in P3; then add migrations, deployment, and operational evidence in P4. This document and the [app state graph](docs/codebase-state-graph.md) should be refreshed when those gates are met.
