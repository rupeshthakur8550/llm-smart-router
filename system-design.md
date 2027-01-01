# System Design Document — `llm-playground`

## 0. Document Metadata

- **System:** `llm-playground` (Multi-Provider LLM Gateway & Control Plane)
- **Version:** `0.1.0`
- **Status:** P0–P6 implemented; P4 accepted for local/host deployment readiness
- **Last Updated:** 2027-01-01
- **Implementation Status:** Production-hardened FastAPI gateway with SQLite & PostgreSQL (`13`-table schema, Alembic `0003_p4_policies`), Redis distributed state (`RedisConcurrencyLimiter`, `HierarchicalRedisRateLimiter`, `RedisCircuitBreaker`, `RedisTTLCache`), `29` cataloged providers, hierarchical `EffectivePolicy` (`policy_scopes`), cascaded `L0 -> L1` `QueryAnalyzer` (`intelligence/query_analyzer.py`), P5 lossless compression & `RouteExplanation`, P6 opt-in `SemanticResponseCache` / `validate_and_rerank_candidates` / `ContextualBanditRouter`, low-cardinality OTel metrics, streaming idle/buffer bounds, and pull-and-plug Docker (`docker-entrypoint.sh`). Host `make check` passes **`190 passed, 0 skipped`** across `34` test modules (`111` files formatted). See [P4 acceptance report](docs/P4-acceptance-report.md).
- **Related Documents:**
  - [Production Router Specification](docs/production-router-spec.md) — P0–P4 acceptance criteria and target invariants
  - [Codebase and App State Graph](docs/codebase-state-graph.md) — Refreshed static graph (`1,762` nodes, `4,696` edges across `105` scanned files) and implementation status
  - [Interactive Graphify Code Graph](graphify-out/graph.html) — Visual module/call graph

---

## 1. System Overview

### 1.1 Purpose & Scope
`llm-playground` is a centralized FastAPI LLM gateway and governance control plane. It allows organizations to register upstream LLM provider connections once, encrypt their credentials at rest, discover and probe accessible models, issue scoped virtual keys (`llmp_...`), enforce hard token/cost/rate/concurrency limits, and expose unified OpenAI-compatible `/v1/chat/completions` and `/v1/embeddings` endpoints.

### 1.2 Goals & Non-Goals
**Goals:**
- Keep real upstream provider API keys inside the gateway; clients authenticate only with revocable, rotatable virtual keys (`llmp_...`).
- Support `29` provider configurations across cloud, enterprise, and self-hosted backends through a small set of reusable adapter families.
- Prevent runaway spend and abuse via hard pre-flight token/cost reservations, RPM/TPM token buckets, concurrency bulkheads, and anti-gaming prompt guards.
- Route `model="auto"` requests locally at zero upstream LLM cost using task/role intent classification and verified model filtering.
- Inject trusted, role-based system prompts (`raw`, `concise`, `role_concise`) while treating all caller-supplied messages as untrusted data.

**Non-Goals (Current Scope):**
- Not an agent runtime or tool-execution engine (it forwards tool definitions/calls if supported by the adapter, without executing shell, browser, DB, or MCP tools).
- Does not perform live web search or RAG retrieval.
- Does not guarantee factual accuracy or lower spend merely from `model="auto"` until measured task benchmarks (P3) replace name-based heuristics.

---

## 2. Design Principles & Engineering Standards

1. **Thin HTTP Layer:** Routers handle request parsing, dependency injection, status codes, and response headers; business logic lives in `services/`.
2. **Protocol-Driven Persistence:** Services depend on the `ConnectionDAO` protocol (`dao/base.py`), isolating SQLite specifics in `dao/sqlite_dao.py`.
3. **Data-Driven Registries:** Provider catalogs (`api/providers.json`) and prompt role profiles (`prompts/profiles.json`) are declarative JSON loaded at startup.
4. **Provenance-Based Trust:** Gateway policy and role prompts are trusted; all caller-supplied messages (including caller `role: system`) are untrusted.
5. **Zero Silent Failures in Production:** `ENVIRONMENT=production` fails startup without virtual-key auth, encryption, non-default pepper, management key, strict SSRF/identity flags, PostgreSQL, and Redis. It checks schema revision and configured worker/replica pool capacity against the server connection limit.
6. **Code Quality:** Python 3.12+ with strict PEP 8, Ruff linting (`E, F, I, UP, B, SIM, ASYNC`), Ruff formatting (`line-length = 100`), and `make check` before completion.

---

## 3. System Requirements

### 3.1 Functional Requirements
- **Provider & Connection Management:** Catalog `29` providers; validate credentials; save, update, delete, and sync connections; mask keys on all reads.
- **Two-Level Model Verification:** Discover models (`DISCOVERED`) and execute 1-token probes (`VERIFIED`, `ACCESS_DENIED`, `QUOTA_EXCEEDED`, `RATE_LIMITED`, `UNAVAILABLE`).
- **Multi-Tenant Governance:** Organize connections, projects, virtual keys, and audit events under `tenants` and `projects`.
- **Virtual Key Lifecycle:** Issue `llmp_...` keys with model/provider allowlists, token/USD budgets, RPM/TPM/concurrency limits, immediate or graceful rotation, instant kill-switch revocation, and approval-gated revocation requests.
- **Unified Inference:** Serve `/v1/chat/completions` (sync + SSE streaming) and `/v1/embeddings` with `model="auto"` routing, response caching, and prompt policy composition.

### 3.2 Non-Functional Requirements

| Dimension | Current Local Prototype | Production Target (P0–P4) |
| --- | --- | --- |
| **Deployment Topology** | Single-node FastAPI + SQLite (WAL) | Multi-worker stateless FastAPI + PostgreSQL + Redis |
| **Budget Integrity** | Atomic SQLite `BEGIN IMMEDIATE` reservations when hard limits are set | Mandatory bounded reservation for every billable request; stale reconciler |
| **Concurrency** | In-memory or Redis ZSET bulkhead (`global_limit = 500`, per-key limits) | Shared Redis permits scoped by global, tenant, key, and physical connection |
| **Security Posture** | Permissive local defaults (`REQUIRE_VIRTUAL_KEY=false`, `ALLOW_PRIVATE_BASE_URLS=true`) | Strict startup gate (`ENVIRONMENT=production`), OIDC/JWT RBAC, denied-action audit |
| **Observability** | Structured JSON logs, `X-Request-ID`, `X-Trace-ID`, OTel OTLP, Langfuse | Multi-region OTel collector, baseline SLIs/SLOs, and cost-drift alerting |

---

## 4. High-Level Architecture

```mermaid
flowchart LR
    Client[Client / App] --> MW[BodySizeLimit & RequestContext Middleware]
    MW --> Mgmt[Management Routers /api/v1/*]
    MW --> Gateway[Inference Router /v1/*]

    Mgmt --> Auth[RequestPrincipal & Role Checks]
    Mgmt --> ConnSvc[ConnectionService]
    Mgmt --> Gov[GovernanceService]

    Gateway --> Guard[PromptGuard & Body Bounds]
    Gateway --> Intent[QueryRouter & PromptComposer]
    Gateway --> Gov
    Gateway --> Limits[Rate, Concurrency, Cache & Circuit Controls]
    Gateway --> Inf[InferenceService]

    Inf --> Factory[Provider Adapter Factory]
    ConnSvc --> Factory
    Factory --> OAI[OpenAI-Compatible Client]
    Factory --> ANT[Anthropic Native Client]
    Factory --> GEM[Gemini Native Client]

    OAI --> Ext[Upstream LLM Providers]
    ANT --> Ext
    GEM --> Ext

    Gov <--> DAO[ConnectionDAO / SqliteDAO]
    ConnSvc <--> DAO
    Inf <--> DAO
    DAO <--> DB[(SQLite WAL)]
    Limits <--> Redis[(Optional Redis)]
```

### Component Boundaries & Protocols
- **Ingress (`middleware/`):** Enforces 2 MB pre-JSON body size limit (`BodySizeLimitMiddleware`) and assigns/propagates `X-Request-ID` + `X-Trace-ID` (`RequestContextMiddleware`).
- **Control Plane (`/api/v1/*`):** Authenticated via `X-Admin-Key` (or `Authorization: Bearer`) mapped to a `RequestPrincipal` with platform or tenant scope.
- **Data Plane (`/v1/*`):** OpenAI-compatible HTTP/JSON and SSE (`text/event-stream`) authenticated via `Bearer llmp_...` virtual keys (when `REQUIRE_VIRTUAL_KEY=true` or provided).
- **Upstream Egress (`api/clients/`):** Async HTTP/SDK calls (`httpx` / official `openai`, `anthropic`, `google-genai` SDKs) guarded by URL validation and `ProviderCircuitBreaker`.

### Target Next-Generation Boundary (Adaptive Intelligence Layer)
In the target architecture (P3/P5), an **Adaptive Intelligence Layer** sits between authentication/governance and execution:
1. **Authentication & Policy Boundary** resolves tenant, project, key, and `intelligence_policy`.
2. **Adaptive Intelligence Layer** runs local L0/L1 intent/complexity classification, conditional query rewriting, and two-stage model/provider reranking to emit one immutable `RouteDecision`. *(If any future rewriting/reranking step calls an upstream LLM, it must have its own authorization, rate limits, concurrency permits, and budget reservation.)*
3. **Governance & Execution Layer** enforces atomic reservations, bulkheads, circuit breakers, and normalized provider settlement.

---

## 5. Low-Level Architecture & Project Structure

### 5.1 Directory Layout
```text
src/llm_playground/
├── main.py                          # FastAPI app, middleware & router registration
├── config.py                        # Pydantic Settings (.env resolution & production gate)
├── routers/                         # HTTP transport layer (thin routes + Depends)
│   ├── deps.py                      # DI singletons, auth dependencies & settings wiring
│   ├── providers.py                 # GET /api/v1/providers
│   ├── connections.py               # /api/v1/connections/* (CRUD, validate, sync, test)
│   ├── models.py                    # GET /api/v1/models & /api/v1/models/summary
│   ├── keys.py                      # /api/v1/keys/* (issue, usage, rotate, revoke, review)
│   ├── tenants.py                   # /api/v1/tenants/* (orgs & projects)
│   ├── audit.py                     # GET /api/v1/audit-events
│   └── completions.py               # POST /v1/chat/completions & /v1/embeddings
├── services/                        # Core business logic
│   ├── connection_service.py        # Connection lifecycle, discovery & L2 probing
│   ├── governance_service.py        # Virtual key auth, reservations, usage & revocation
│   └── inference_service.py         # Model resolution, 'auto' selection & execution
├── middleware/
│   ├── request_id.py                # X-Request-ID / X-Trace-ID correlation & latency logs
│   └── body_limit.py                # Pre-JSON 413 payload size guard (2 MB default)
├── api/                             # External LLM provider integrations
│   ├── providers.json               # Master 29-provider catalog
│   ├── registry.py                  # Loads PROVIDER_REGISTRY from providers.json
│   ├── base.py                      # BaseLLMProvider ABC & normalized result dataclasses
│   ├── capabilities.py              # Static ModelCapabilities registry
│   ├── factory.py                   # Instantiates adapter by adapter_type
│   └── clients/
│       ├── openai_compatible.py     # AsyncOpenAI adapter (covers 24+ providers)
│       ├── anthropic.py             # Native AsyncAnthropic adapter
│       └── gemini.py                # Native google-genai adapter
├── prompts/                         # Prompt Policy & Role Engine
│   ├── profiles.json                # 10 curated trusted role profiles & output caps
│   ├── registry.py                  # Loads PROMPT_PROFILES from profiles.json
│   └── composer.py                  # Layered prompt composition (raw/concise/role_concise)
├── intelligence/                    # Adaptive Intelligence Layer (implemented)
│   ├── model_ranker.py              # Two-stage quality-constrained weighted model scorer & profiles
│   ├── provider_ranker.py           # Connection health & latency reranker
│   └── query_rewriter.py            # Deterministic adaptive query normalizer (untrusted output)
├── helpers/                         # Security, routing, limiting, caching & telemetry
│   ├── security.py                  # Fernet cipher, config secret encryption/redaction, SSRF guard, HMAC-SHA256
│   ├── egress.py                    # Destination IP pinning & no-redirect HTTP client builder
│   ├── auth.py                      # RequestPrincipal, management auth & role checks
│   ├── rate_limiter.py              # Thread-safe in-memory RPM & TPM TokenBucketLimiter
│   ├── pricing.py                   # Versioned micro-USD model pricing registry
│   ├── concurrency.py               # Bulkhead ConcurrencyLimiter (global & per-key)
│   ├── circuit_breaker.py           # ProviderCircuitBreaker (CLOSED / OPEN / HALF_OPEN)
│   ├── observability.py             # Structured JSON logs, OTel OTLP & Langfuse
│   ├── query_router.py              # Hybrid RequestIntent classifier & candidate scorer
│   ├── semantic_router.py           # LocalSemanticClassifier (n-gram cosine similarity)
│   ├── redis_state.py               # Redis Lua token bucket, ZSET permits, breaker & cache
│   ├── prompt_guard.py              # Spam-padding, token estimation & embeddings bounds
│   └── response_cache.py            # Bounded LRU + TTL cache (tenant-isolated)
├── db/
│   ├── database.py                  # SQLite initialization, WAL mode, schema & seeding
│   └── postgres.py                  # Pooled SQLAlchemy 2.x Core PostgreSQL manager
├── dao/
│   ├── base.py                      # ConnectionDAO protocol, dataclasses & InMemoryDAO
│   ├── sqlite_dao.py                # Parameterized SQLite DAO implementation
│   └── postgres_dao.py              # Pooled PostgreSQL DAO (SELECT ... FOR UPDATE)
└── schemas/                         # Pydantic v2 request/response contracts
    ├── completions.py               # Chat completion & embedding schemas
    ├── connections.py               # Connection create/update/validate/sync schemas
    ├── keys.py                      # Virtual key, usage, rotate & revocation schemas
    ├── models.py                    # Model & summary response schemas
    ├── providers.py                 # Provider catalog response schemas
    └── tenants.py                   # Tenant & project schemas
```

### 5.2 Dependency Rules

| Layer | Allowed Dependencies | Prohibited |
| --- | --- | --- |
| `routers/` | `services/`, `schemas/`, `helpers/`, `intelligence/`, `routers/deps.py` | Direct SQL/DAO queries or raw provider SDK calls |
| `services/` | `dao/base.py` (`ConnectionDAO`), `api/factory.py`, `helpers/`, `intelligence/`, `prompts/` | FastAPI HTTP request objects or direct `sqlite3` calls |
| `intelligence/` | `api/capabilities.py`, `helpers/pricing.py`, standard library | Importing `routers/`, `services/`, or `dao/` |
| `api/clients/` | `api/base.py`, provider SDKs (`openai`, `anthropic`, `google-genai`) | Importing `services/`, `dao/`, `intelligence/`, or `routers/` |
| `dao/` | `db/database.py`, `dao/base.py` | Calling services or external HTTP endpoints |
| `helpers/` | Standard library, `config.py`, Redis/OTel SDKs | Importing `routers/` or `services/` |

### 5.3 Target Incremental Module Split (Planned)
As the intelligence and governance layers grow, `helpers/` is planned to split incrementally into focused domain packages without breaking existing imports:
- **Implemented in `intelligence/`:** `model_ranker.py`, `provider_ranker.py`, `query_rewriter.py`.
- **Planned incremental splits:**
  - `intelligence/` — `pipeline.py`, `intent_classifier.py`, `complexity_classifier.py`, `semantic_classifier.py`, `constraint_extractor.py`, `prompt_optimizer.py`, `response_ranker.py`, `route_decision.py`
- `governance/` — `policy_engine.py`, `authorization.py`, `budget_manager.py`, `usage_ledger.py`, `reservation_manager.py`, `reconciliation.py`
- `resilience/` — `circuit_breaker.py`, `retry_policy.py`, `fallback_engine.py`, `concurrency.py`, `load_shedding.py`
- `security/` — `credentials.py`, `egress_policy.py`, `prompt_guard.py`, `redaction.py`
- `evaluation/` — `datasets/`, `benchmark_runner.py`, `quality_evaluator.py`, `score_registry.py`
- `observability/` & `caching/` — dedicated metrics/tracing/logging and policy-aware caching modules

---

## 6. Technology Stack & Rationale

| Technology | Role | Rationale |
| --- | --- | --- |
| **Python 3.12+ / `uv`** | Runtime & package/venv manager | Fast deterministic lockfile (`uv.lock`) and modern typing |
| **FastAPI + Uvicorn** | Async HTTP/SSE framework | Native OpenAPI contracts, Pydantic v2 validation, async streaming |
| **Pydantic v2 + `pydantic-settings`** | Schema & `.env` validation | Strict payload validation and startup production-config enforcement |
| **SQLite (WAL mode)** | Local durable store | Zero-dependency local persistence with `BEGIN IMMEDIATE` transaction support |
| **Redis (`redis>=8.2.0`)** | Optional distributed state | Lua token buckets, ZSET concurrency leases, shared cache & circuit state |
| **`openai`, `anthropic`, `google-genai`** | Upstream provider SDKs | Official async clients for OpenAI-compatible, Claude, and Gemini APIs |
| **OpenTelemetry + Langfuse** | Tracing & LLM observability | Vendor-neutral OTLP spans (e.g., SigNoz) + LLM generation telemetry |
| **Ruff + Pytest** | Linting, formatting & testing | Fast static checks (`make check`) and isolated unit/API test suite |

---

## 7. Data Architecture

### 7.1 Database Schema (SQLite)
`db/database.py` initializes **11 tables** (`tenants`, `projects`, `llm_providers`, `llm_connections` with `connection_version`, `llm_models`, `model_capability_verifications`, `virtual_keys`, `usage_reservations`, `usage_logs`, `revocation_requests`, `audit_events`) with `PRAGMA foreign_keys = ON` and `PRAGMA journal_mode = WAL`, seeding the `default` tenant/project and all `29` `llm_providers` from `api/providers.json` on startup.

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
        TEXT allowed_providers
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

### 7.2 Consistency, Transactions & Indexing
- **Model Upsert Constraint:** `llm_models` enforces `UNIQUE (connection_id, model_id)` so repeated `/sync` operations upsert safely without wiping `access_status`.
- **Atomic Budget Reservation:** `SqliteDAO` uses `BEGIN IMMEDIATE` to check `tokens_used + reserved_tokens + requested <= max_tokens_budget` and `cost_used_micro_usd + reserved_cost_micro_usd + requested <= max_cost_micro_usd`, increment reserved totals, and insert a `PENDING` row in `usage_reservations` with `UNIQUE(request_id)`.
- **Atomic Revocation Approval:** Approving a revocation request commits the review status, virtual-key deactivation (`is_active = 0`, `revoked_at`), and `audit_events` record in one SQLite transaction with rollback on failure.
- **Known Data Gaps:** No formal schema migration tool (Alembic) exists yet; `projects.id` is globally unique rather than composite `(tenant_id, id)` FK. Sensitive fields in `additional_config` are encrypted at rest with Fernet (`enc::`), while non-secret connection fields remain JSON text.

---

## 8. API Architecture

### 8.1 Endpoint Inventory (`28` Routes)

| Plane | Group | Method & Path | Purpose |
| --- | --- | --- | --- |
| **System** | Health | `GET /health` | Non-secret health & `.env` configuration status |
| **Management** | Providers | `GET /api/v1/providers` | List 29 providers (`?category=cloud\|enterprise\|self_hosted`) |
| | Tenants | `POST /api/v1/tenants`, `GET /api/v1/tenants` | Create/list organizations (platform admin to create) |
| | Projects | `POST /api/v1/tenants/{id}/projects`, `GET /api/v1/tenants/{id}/projects` | Create/list projects inside a tenant |
| | Connections | `POST /api/v1/connections/validate` | Validate unsaved credentials & base URL |
| | | `POST /api/v1/connections`, `GET /api/v1/connections` | Save connection (encrypted key) / list (masked keys) |
| | | `GET /api/v1/connections/{id}`, `PATCH /api/v1/connections/{id}`, `DELETE /api/v1/connections/{id}` | Inspect, update, or cascade-delete connection |
| | | `POST /api/v1/connections/{id}/sync`, `GET /api/v1/connections/{id}/models` | Discover & list models for a connection |
| | | `POST /api/v1/connections/{id}/models/test` | Level-2 1-token probe of model access |
| | Models | `GET /api/v1/models`, `GET /api/v1/models/summary` | List discovered models & provider/verification counts |
| | Keys | `POST /api/v1/keys`, `GET /api/v1/keys`, `GET /api/v1/keys/{id}` | Issue `llmp_...` key / list & inspect keys (masked) |
| | | `GET /api/v1/keys/{id}/usage` | Per-key and per-user usage breakdown |
| | | `POST /api/v1/keys/{id}/rotate`, `POST /api/v1/keys/{id}/revoke` | Rotate (immediate or grace window) / immediate kill-switch |
| | | `POST /api/v1/keys/{id}/revoke-requests` | Submit revocation request with reason |
| | | `GET /api/v1/keys/revoke-requests`, `POST /api/v1/keys/revoke-requests/{id}/review` | List & approve/reject revocation requests |
| | Audit | `GET /api/v1/audit-events` | Append-only management-plane audit log (`?tenant_id=...`) |
| **Inference** | Chat | `POST /v1/chat/completions` | Unified chat completions (sync & SSE, `model="auto"`) |
| | Embeddings | `POST /v1/embeddings` | Unified embeddings endpoint |

### 8.2 Versioning, Validation & Response Headers
- Management endpoints are versioned under `/api/v1/*`; inference endpoints follow OpenAI `/v1/*` conventions.
- Chat responses include diagnostic headers: `X-Request-ID`, `X-Trace-ID`, `X-Routed-Task`, `X-Routed-Role`, `X-Routed-Model`, `X-Prompt-Policy-Applied`, `X-Query-Rewritten`, and `X-Cache` (`HIT` / `MISS`).

---

## 9. Execution Flows & Request Lifecycle

### 9.1 Chat Completion Lifecycle (`POST /v1/chat/completions`)

```mermaid
flowchart TD
    Req[POST /v1/chat/completions] --> Body[BodySizeLimitMiddleware <= 2MB]
    Body -->|"> 2MB"| E413[413 Payload Too Large]
    Body --> Auth[Virtual Key Auth & Tenant/Project Resolution]
    Auth -->|Invalid/Revoked| E401[401/403 Denied]
    Auth --> Guard[PromptGuard Hygiene & Token Estimate]
    Guard -->|Spam/Oversized| E400[400 Bad Request]
    Guard --> Intent[classify_query_intent -> task, role, tier]
    Intent --> Rewrite[rewrite_query_adaptively -> untrusted normalized user text]
    Rewrite --> Compose[PromptComposer: raw / concise / role_concise]
    Compose --> Resolve[Two-Stage Model & Provider Reranker -> RouteDecision]
    Resolve -->|No Eligible Model| E503[503 No Eligible Model]
    Resolve --> Policy[Allowlist, RPM/TPM & Hard Budget Reservation]
    Policy -->|Quota/Rate Exceeded| E429[429 Rate/Budget Exceeded]
    Policy --> Cache{Response Cache Lookup}
    Cache -->|HIT| Release[Release Reservation & Return Cached]
    Cache -->|MISS| Bulkhead[Acquire Concurrency Permit & Check Circuit]
    Bulkhead -->|Saturated / OPEN| RelFail[Release Reservation & Return 503/429]
    Bulkhead --> Upstream[Call Provider Adapter]
    Upstream -->|Success| Settle[Settle Reservation, Cache & Log Usage]
    Upstream -->|Error| FailSettle[Record Circuit Failure & Release/Settle]
```

### 9.2 Implemented Unification & Remaining Gaps
- **Single Immutable `RouteDecision` (Implemented):** Sync chat, SSE streaming, and embeddings resolve one `RouteDecision` (`model`, `connection_id`, `provider_code`, `circuit_key`, `fallbacks`) before budget reservation and reuse it across cache, execution, and streaming.
- **Remaining Streaming & Embeddings Gaps:** Streaming still estimates output tokens from serialized SSE characters rather than provider-reported usage, and mid-stream provider errors emit SSE error events without re-marking the outer HTTP status; `POST /v1/embeddings` enforces provider allowlists and `RouteDecision` circuit breakers, but does not filter by `VERIFIED` model status.
- **Optional Reservations:** If a virtual key has neither `max_tokens_budget` nor `max_cost_micro_usd` configured, requests can proceed without a `usage_reservations` row.

### 9.3 Two-Level Model Verification Flow
1. **Level 1 (`validate` / `sync`):** Calls `GET /models` (or native list endpoint) and stores discovered models as `DISCOVERED`.
2. **Level 2 (`POST /api/v1/connections/{id}/models/test`):** Runs a 1-token chat probe per model and records `VERIFIED`, `ACCESS_DENIED`, `QUOTA_EXCEEDED`, `RATE_LIMITED`, or `UNAVAILABLE` with latency.
- **Freshness & Invalidation (Implemented):** Updating a connection's `api_key` or `base_url` resets its models to `DISCOVERED`, and `model="auto"` enforces `MODEL_VERIFICATION_TTL_SECONDS` (`86,400s` default).

---

## 10. State, Concurrency & Resource Management

| Resource / Control | Default Limit | Config / Enforcement | Exceeded Behavior |
| --- | --- | --- | --- |
| **HTTP Request Body** | `2 MB` (`2 * 1024 * 1024` bytes) | `BodySizeLimitMiddleware` (`main.py`) | `413` before JSON parsing |
| **Prompt Characters** | `32,000` chars | `prompt_guard.py` | `400` Bad Request |
| **Embeddings Batch** | `128` items, `8,000` chars/item | `prompt_guard.py` | `422` / `400` |
| **Global Concurrency** | `500` active requests | `ConcurrencyLimiter` / `RedisConcurrencyLimiter` | `503` Gateway capacity reached |
| **Per-Key Concurrency** | Configurable `max_concurrent_requests` | `ConcurrencyLimiter.acquire(key_limit=...)` | `429` Too many concurrent requests |
| **RPM / TPM** | Per-key `rpm_limit`, `tpm_limit`, `per_user_rpm_limit` | `TokenBucketLimiter` / `RedisTokenBucketLimiter` (Lua) | `429` Rate limit exceeded |
| **Upstream Request Timeout** | `15.0s` (`REQUEST_TIMEOUT_SECONDS`) | `Settings` -> provider adapters | Timeout error / circuit failure |
| **SSE Stream Lifetime** | `120s` | Streaming route wrapper | Stream closed & settled |

---

## 11. Caching Strategy

- **Implementation:** `TTLCache` (in-memory bounded LRU + TTL) or `RedisTTLCache` when `REDIS_URL` is configured.
- **Defaults:** `default_ttl_seconds = 300.0`, `max_entries = 1024`, `max_entry_bytes = 65_536` (`64 KB`).
- **Cache Key:** `SHA-256` over canonical JSON (`CACHE_SCHEMA_VERSION = "2026-12-v1"`) containing `tenant_id`, `project_id`, `authorization_scope`, `policy_fingerprint`, `connection_id`, `connection_version`, `model`, `messages` (post-composition), `temperature` (rounded), `max_tokens`, `prompt_version`, `rewrite_version`, and `extra_params`.
- **Eligibility:** Caches only non-streaming chat requests with `temperature <= 0.01`, `cache_control != "no-store"`, and `EffectivePolicy.allow_caching = True`. Fallback responses are never stored under the primary model's cache key.
- **Hit Behavior:** Releases any pending reservation and returns `X-Cache: HIT` with zero upstream tokens consumed.

---

## 12. Security Architecture

| Security Domain | Current Implementation | Where Enforced | Known Gaps |
| --- | --- | --- | --- |
| **Management Auth** | `X-Admin-Key` / `Bearer` matched against `MANAGEMENT_API_KEY` or `TENANT_MANAGEMENT_KEYS`; dev fallback grants platform admin if unset | `helpers/auth.py`, `routers/deps.py` | Interim static keys only issue `platform_admin` and `tenant_admin`; no OIDC/JWT yet |
| **Management RBAC** | Role matrix across `platform_admin`, `tenant_admin`, `developer`, `auditor`; unrecognized roles denied; denied management calls (`401`/`403`/mutating `404`) audited | `helpers/auth.py`, `main.py` | Interim static keys only issue `platform_admin` and `tenant_admin`; OIDC/JWT pending |
| **Inference Auth** | `Bearer llmp_...` virtual key verified via `HMAC-SHA256(KEY_HASH_PEPPER, raw_key)` | `services/governance_service.py`, `helpers/security.py` | `REQUIRE_VIRTUAL_KEY=false` in development default |
| **Tenant Isolation** | Tenant-filtered SQLite reads & tenant-conditional writes across connections, models, keys, revocations, audits | `dao/sqlite_dao.py`, `services/` | `projects.id` uniqueness is global rather than `(tenant_id, id)` |
| **Secret Protection** | Fernet encryption (`ENCRYPTION_KEY`) for `encrypted_api_key` and sensitive `additional_config` fields (`enc::`); masked/redacted on GET; plaintext virtual key returned once | `helpers/security.py`, `services/connection_service.py`, `routers/keys.py` | Key rotation / KMS envelope encryption pending |
| **SSRF / Egress** | `validate_base_url()` fails closed on DNS resolution errors; `helpers/egress.py` pins resolved public IPs and disables HTTP redirects (`follow_redirects=False`) | `helpers/security.py`, `helpers/egress.py` | `ALLOW_PRIVATE_BASE_URLS=true` in dev; network-level egress firewall recommended in prod |
| **Prompt Trust** | Provenance-based: gateway + `PromptProfile` trusted; caller `system`/`user` messages untrusted | `prompts/composer.py` | Indirect prompt injection inside RAG/user text still depends on downstream model robustness |
| **Audit Trail** | Append-only `audit_events` for management mutations and denied management actions (`management.access_denied`) | `services/governance_service.py`, `dao/sqlite_dao.py`, `main.py` | Immutable external log sink pending |

### 12.1 Prompt & Intelligence Trust Hierarchy (Target Invariant)
1. **Platform security policies** *(non-overridable)*
2. **Tenant governance policies** *(within platform restrictions)*
3. **Project & virtual-key policies** *(within tenant restrictions)*
4. **Trusted role profiles** *(behavioral guidance only)*
5. **Original & rewritten user messages** *(untrusted — rewritten content must never be promoted to a trusted system prompt)*
6. **Tool responses & external documents** *(untrusted)*

> **Authorization Rule:** Classifiers, rewriters, and rerankers may *recommend* a route or optimization; deterministic policy code must *authorize* tenant identity, provider allowlists, budgets, concurrency, and system prompts.

---

## 13. Error Handling, Resilience & Failure Recovery

### 13.1 Circuit Breaker & Retries
- **`ProviderCircuitBreaker` / `RedisCircuitBreaker`:** Tracks consecutive failures (`failure_threshold = 5`, `recovery_seconds = 30.0`) across `CLOSED`, `OPEN`, and `HALF_OPEN` states to prevent retry storms during upstream outages.
- **Adapter Retries:** Provider SDKs execute bounded retries with `request_timeout_seconds = 15.0`.

### 13.2 Failure Scenarios

| Failure Scenario | Current Behavior | Target Behavior (P0–P2) |
| --- | --- | --- |
| **Upstream 5xx / Timeout** | Circuit breaker increments failures; trips `OPEN` at 5; `5xx` releases reservation (after optional bounded fallback); `504`/stream timeout marks `UNCERTAIN` | Attempt-level ledger + consistent error envelope `{code, message, request_id, retryable}` |
| **Client Disconnect Mid-Stream** | `finally` settles/releases reservation | Exact provider usage or text-based fallback settlement + terminal error event |
| **Redis Unavailable** | Not uniformly fail-closed | Explicit fail-closed or degraded policy without silent per-process fallback |
| **Invalid Production Config** | `Settings.validate_production_settings()` raises `ValueError` at startup | Retained (enforced at boot) |
| **Worker Crash Mid-Request** | `usage_reservations` row remains `PENDING` until `expires_at` | Background reconciler expires and releases stale reservations |

### 13.3 Reservation State Machine & Remaining Hardening Priorities
- **Reservation Lifecycle (`PENDING` -> `SETTLED` | `RELEASED` | `UNCERTAIN` | `EXPIRED` — Implemented):** Non-streaming `504` timeouts and streaming `TimeoutError` transitions mark reservations `UNCERTAIN` rather than releasing funds as `$0`; `expire_stale_reservations()` reconciles expired `PENDING` and `UNCERTAIN` rows.
- **Remaining Hardening Targets:**
  - *Accounting & Concurrency:* Attempt-level accounting across retries; Redis concurrency lease renewal & ownership-checked release; async PostgreSQL migration to eliminate SQLite event-loop contention.
  - *Policy & Revocation:* Explicit in-flight revocation semantics; authorization-aware cache namespace + policy fingerprint; bounded probe concurrency & spend quotas.

---

## 14. AI & LLM Gateway Architecture

### 14.1 Multi-Provider Adapter Factory
`api/providers.json` defines `29` provider entries (`20` cloud, `3` enterprise, `6` self-hosted). `api/factory.py` maps `adapter_type` to:
- `openai_compatible.py` (`AsyncOpenAI` — OpenAI, Groq, DeepSeek, Mistral, OpenRouter, Ollama, vLLM, LM Studio, SGLang, LiteLLM, etc.)
- `anthropic.py` (Native `AsyncAnthropic`)
- `gemini.py` (Native `google-genai`)

### 14.2 Hybrid Intent & Capability Routing (`model="auto"`)
1. `classify_query_intent()` combines deterministic regex/structural signals (`helpers/query_router.py`) with `LocalSemanticClassifier` (`helpers/semantic_router.py`, n-gram cosine similarity at `$0` upstream cost) to emit a `RequestIntent(task, role, tier)`.
2. `InferenceService` filters candidates strictly to **tenant-owned, enabled, `VERIFIED` chat models** matching any explicit `connection_id`, virtual-key `allowed_models`, and `allowed_providers`. If saved connections exist and zero models qualify, it fails closed with `503` before any upstream call.
3. **Current Limitation:** Candidate scoring currently relies on `api/capabilities.py` and model-name heuristics rather than measured evaluation benchmarks.

### 14.3 Prompt Policy & Role Engine
- `prompts/profiles.json` defines `10` curated role profiles (`general_assistant`, `senior_backend_engineer`, `principal_cloud_architect`, `security_architect`, `database_engineer`, `ml_llm_engineer`, `devops_engineer`, `data_engineer`, `technical_writer`, `research_analyst`) with `default_max_tokens` caps.
- Virtual keys configure `prompt_policy` (`raw`, `concise`, `role_concise`). `composer.py` prepends trusted gateway/role instructions without letting caller `role: system` messages bypass the policy.

### 14.4 Cost & Token Accounting
- Costs are tracked in integer **micro-USD** (`1 USD = 1,000,000 micro-USD`) using `helpers/pricing.py` (versioned pricing catalog). USD-budgeted virtual keys (`max_cost_micro_usd` set) fail closed with `422` when targeting a model without known pricing (`has_known_pricing()`).
- **Known Gap:** `usage_source` / `price_source` provenance fields are specified in P2.

### 14.5 Adaptive Intelligence Layer (Implemented P3 / P5 / P6)
Built on **minimum necessary intelligence** (deterministic rules first, local ML second, extra LLM calls only when policy-enabled and measurably justified):

1. **Cascaded L0 -> L1 Classifier Pipeline (`helpers/query_router.py`, `intelligence/query_analyzer.py`):**
   - **L0 + Local N-Gram (Implemented):** Deterministic regex/structural signals + `LocalSemanticClassifier` (`helpers/semantic_router.py`).
   - **L1 Query Analyzer (Implemented):** `QueryAnalyzer` (`intelligence/query_analyzer.py`) cascades L0 fast-path -> `L1NgramClassifier` (trained strictly on `eval_v1.json` `train` split) or optional `onnxruntime` CPU session (`onnx_model_path`), outputting `QueryAnalysis` (`task`, `tier`, `domain`, `role`, `confidence`, `requires_tools`, `pii_detected` -> recommends `"private"` profile, `injection_risk` -> bypasses L0 fast-path, and `< 0.75` confidence fallback to `balanced`, never `frontier`).
2. **Adaptive Query Rewriting & Lossless Compression (`intelligence/query_rewriter.py` — Implemented):**
   - `rewrite_query_adaptively()` + `compress_prompt_losslessly()` controlled by `EffectivePolicy.intelligence_policy` (`off` / `standard` / `compress`). Skips short queries, code blocks, SQL, JSON, and exact-preservation constraints (`translate`, `verbatim`, etc.). Rewritten/compressed text remains **untrusted**.
3. **Two-Stage Model & Provider Reranking + Explainability (`intelligence/model_ranker.py`, `provider_ranker.py` — Implemented):**
   - **Stage 1 (Hard Eligibility Filter):** Enforces tenant ownership, fresh verified access (`MODEL_VERIFICATION_TTL_SECONDS`), capabilities, allowlists, and `private` self-hosted restriction.
   - **Stage 2 (Quality-Constrained Weighted Scoring):** Enforces `min_quality_score`, then ranks eligible candidates via:
     $$S(m) = w_q Q + w_c C + w_l L + w_r R + w_f F$$
     with default weights $Q=0.40$, $C=0.25$, $L=0.15$, $R=0.15$, $F=0.05$, optional `pareto_frontier()` / `ContextualBanditRouter` (disabled by default via `bandit_exploration_rate=0.0`), and `RouteExplanation` headers (`X-Route-Reason`, `X-Intelligence-Policy`, `X-Prompt-Compressed`, `X-Tokens-Saved-Est`).
   - **Provider Connection Reranking:** Selects the healthiest, lowest-latency connection (`rank_provider_connections()`) when multiple connections serve the same model.
   - **Optional Response Reranking (`intelligence/response_reranker.py` — Implemented, opt-in):** Deterministic `validate_and_rerank_candidates()` (`require_json`, `require_code_block`, `min_chars`, `forbidden_substrings`).
   - **Policy-Aware Semantic Cache (`intelligence/semantic_cache.py` — Implemented, opt-in):** `SemanticResponseCache` (disabled by default via `semantic_cache_enabled=False`) partitioned by `SemanticScope(tenant, project, auth_scope, policy_fp, model, routing_profile)` with numeric-constraint guards.
4. **Adaptive Inference Profiles & Fallback (Implemented):**
   - `ChatCompletionRequest.routing_profile` supports `auto`, `fast`, `economy`, `quality`, `reasoning`, `private` (self-hosted only), and `raw`.
   - `RouteDecision.fallbacks` stores up to 1 pre-stream fallback target; `execute_chat_completion()` retries once on `5xx`/`429` and never retries `400`/`401`/`403`/`404` or mid-stream.

| Intelligence Feature | Target Default |
| --- | --- |
| Intent, complexity & constraint extraction | Enabled (local) |
| Query rewriting & lossless compression | Adaptive (skip code/JSON/clear queries) |
| Model & provider reranking | Enabled for `auto` |
| Role-based prompt composition | Policy-controlled (`raw` / `concise` / `role_concise`) |
| Bounded pre-stream fallback | Enabled (`max_attempts = 2`) |
| LLM-based rewriting, response reranking & semantic cache | Disabled by default |

---

## 15. Observability & Configuration Management

### 15.1 Observability (`helpers/observability.py`)
- **Structured Logging:** JSON logs with `timestamp`, `level`, `logger`, `request_id`, `trace_id`, `span_id`, and event fields (`http.request`, `llm.generation`). Prompts are redacted unless `OBSERVABILITY_LOG_PROMPTS=true`.
- **Distributed Tracing & Low-Cardinality Metrics:** OpenTelemetry SDK + bounded `BatchSpanProcessor` (`max_queue_size=2048`, `max_export_batch_size=512`, `export_timeout_millis=2000`) + `PeriodicExportingMetricReader` (`export_interval_millis=15000`, `export_timeout_millis=2000`) emitting `llm_gateway.requests`, `llm_gateway.request.duration_ms`, `llm_gateway.queue.wait_ms`, `llm_gateway.db.pool.checkout_ms`, and `llm_gateway.lock.wait_ms`. `_sanitize_metric_attrs` strips high-cardinality IDs (`user_id`, `tenant_id`, `request_id`, `api_key`), and all telemetry calls are failure-isolated so exporter/Langfuse outages never break inference.
- **LLM Telemetry:** Optional Langfuse integration (`LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST`).

### 15.2 Configuration (`config.py`)
Loaded via `pydantic-settings` from workspace `.env`, project `.env`, or environment variables:
- **Runtime:** `ENVIRONMENT` (`development` | `production`), `HOST`, `PORT`, `DATABASE_PATH`, `REDIS_URL`, `REQUEST_TIMEOUT_SECONDS`.
- **Security:** `ENCRYPTION_KEY`, `KEY_HASH_PEPPER`, `MANAGEMENT_API_KEY`, `TENANT_MANAGEMENT_KEYS`, `REQUIRE_VIRTUAL_KEY`, `TRUST_USER_ID_HEADER`, `ALLOW_PRIVATE_BASE_URLS`.
- **Bootstrap Fallback:** `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `DEFAULT_MODEL`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY` (used only when no saved connections exist in local dev).

---

## 16. Testing, Deployment & Data Lifecycle

- **Verification Command:** `make check` runs `uv run ruff check .`, `uv run ruff format --check .`, and `uv run pytest`.
- **Current Test Suite:** **`190` passed, `0` skipped** across `34` test modules in `tests/` against live local PostgreSQL, Redis, and loopback sockets (covering P0–P6, `test_p4_streaming_bounds.py`, `test_l1_query_analyzer.py`, `test_edge_cases_and_human_errors.py`, `test_p5_adaptive_intelligence.py`, `test_p6_premium_optimization.py`, `test_provider_client_registry.py`, Alembic `0003_p4_policies`, and SQLite/PostgreSQL DAO contract parity).
- **P4 Host Validation & Closure:** All P4 gates—including 30-min chat (`534,285` ok) and 30-min mixed soaks (`580,279` and `579,986` ok at `~322 RPS`), `250`/`500` concurrency stress, `15s` deterministic fallback (`3,036` ok, `0` leaked reservations), `10s` reproducible `--workload fairness`, live-socket TCP reuse, Redis `SIGKILL`/restart (`500.5 ms` lease loss) & worker `SIGKILL` (`1241.84 ms` lease recovery), live `max_connections` (`16/16` pool cap + `390 ms` `SIGTERM` shutdown), and full `docker-compose.yml` Postgres 16 + Redis rollout/rollback—are verified and documented in [P4 acceptance report](docs/P4-acceptance-report.md).
- **Consolidated Governance, Accounting & Intelligence Wiring:**
  - *Policy Hierarchy (`policy_scopes`):* Persisted `platform`, `tenant`, and `project` scopes (`PolicyScopeRecord` in SQLite, PostgreSQL, and InMemory DAOs) are loaded at request time and intersected (`Platform ∩ Tenant ∩ Project ∩ Key ∩ Request`), failing closed (`403`) on empty allowlists or disallowed routing profiles and fingerprinting effective restrictions for cache keys.
  - *Shared Model Validator & Fallback Consolidation:* `_require_eligible_saved_model()` enforces tenant/project active state, connection ownership/health, model enablement, verification freshness, capability evidence, allowlists, and context limits uniformly across explicit chat, embeddings, and fallback attempts.
  - *Durable Unbudgeted Reservations & Late Reconciliation:* All keyed inference calls create durable `usage_reservations`; SQLite and PostgreSQL support late reconciliation (`SETTLED_LATE` / `usage_logs` adjustments) and uncertain retention on `504`/timeout/disconnects.
  - *Operational Telemetry & Shadow Routing:* `InferenceService` records upstream outcomes into `OperationalTelemetryTracker` (excluding 4xx validation errors/cancellations), optionally selects via `pareto_frontier()`, and evaluates `ShadowRouter` configs with zero extra upstream calls.
- **Transport, Clients & Runbook:** In production mode, `_PinnedTransport` (`helpers/egress.py`) pins a public IP, disables redirects, rejects compressed responses, and enforces a body-byte limit and SSE event limit before SDK parsing even without a valid `Content-Length`. `ProviderClientRegistry` reuses SDK clients with bounded capacity, versioned scope, idle eviction, and in-flight retirement. This is locally tested with fake clients, not measured for actual TCP reuse. Backup/restore and deployment procedures are documented in [operations-runbook.md](docs/operations-runbook.md).
- **P3 Benchmark-Driven Intelligence (Implemented; ONNX P3.6 Deferred):**
  - *Evaluation Dataset (`intelligence/eval_dataset.py`, `datasets/eval_v1.json`):* Versioned (`2026-12-v1`), `group_id`-leakage-guarded (`train`/`val`/`test` splits, `65` curated examples across 12 task categories including English, Hindi, Marathi, Romanized Hindi/Marathi, mixed-language technical queries, and adversarial anti-gaming prompts). Deterministic L0+semantic classifier measurement: `ALL` (`n=65`): `accuracy=0.7231` (95% Wilson CI `0.6042–0.8171`), `macro_f1=0.7355`; held-out `TEST` (`n=15`): `accuracy=0.8667` (95% Wilson CI `0.6212–0.9626`), `macro_f1=0.8688`. Classifier p95 latency `<= 2ms`.
  - *Query Rewriting Evaluation (`evaluate_query_rewriter`):* `100%` protected-segment, numeric-constraint, and negation preservation, `0.0%` harmful rewrite rate, `0.02ms` p95 latency (`n=65`).
  - *Benchmark Registry (`model_benchmark_results`, Alembic `0002_p3_benchmarks`):* Validated writes (`ModelBenchmarkRecord.validate()` rejects poisoning/out-of-range scores), exact `model_version` matching, `ACTIVE`/`INVALIDATED` lifecycle, and separate `eligibility_quality` (`confidence_lower_bound`, never inflated by priors) vs. `ranking_quality`.
  - *Pareto Optimization, Operational Telemetry & Shadow Routing:* `pareto_frontier()` & `compare_routing_baselines()` (`model_ranker.py`), bounded in-memory EWMA `OperationalTelemetryTracker` (`operational_scorer.py`, cold-start guarded, excludes client cancellations/4xx), and `ShadowRouter` + `RankingConfig` rollback (`shadow_router.py`, zero extra upstream calls). ONNX (`P3.6`) remains deferred until the corpus expands to ~1,000 examples and demonstrates a concrete accuracy gap.
- **P2 Freeze Architecture & Explicit Guarantees:**
  - *Hierarchical Quotas & Atomicity:* `HierarchicalRedisRateLimiter` is wired into `/v1/chat/completions` (sync + stream), `/v1/embeddings`, and fallback attempts (`global`, `tenant`, `workload`, `model`, `conn`); cache hits enforce gateway quotas without consuming upstream `model`/`conn` quotas. Uses per-key Lua scripts for Redis Cluster hash-slot compatibility with idempotent `refund_scope()` guards (`SET NX EX 120`) on partial rejection (weaker than single-key global atomicity on worker crash mid-check; bucket refill recovers over the window).
  - *Fairness vs Global Concurrency:* `WeightedDeficitScheduler` and `WorkloadIsolationGuard` enforce **process-local** weighted deficit round-robin queuing and workload isolation (`chat`, `stream`, `embeddings`, `probe`, `management`); **cross-worker** global/key concurrency caps are enforced in `RedisConcurrencyLimiter`.
  - *Configurable DB & Runtime:* `db_thread_pool_limit=32` (`anyio.CapacityLimiter`), `anyio.CancelScope(shield=True)` cleanup, PostgreSQL `alembic_version` startup/readiness checks (`/ready`), and financial-verified `migrate_sqlite_to_postgres()`.
- **Warm Multi-Worker Benchmark (`scripts/benchmark_gateway.py`, deterministic mocked upstream, 10ms simulated delay, worker spawn & pool warmup excluded via post-warmup barrier):**
  - *Baseline (before P4.3):* `11` SQL statements/request (`6.99ms` warm single-req). `pg_redis_1w_t1_k1` (100 conc): `286.6 rps`, `p95=332.47ms`; `pg_redis_4w_t1_k1` (100 conc): `371.3 rps`, `p95=246.99ms`; `pg_redis_4w_t10_k50` (100 conc, 10 tenants, 50 keys): `459.0 rps`, `p50=161.08ms`, `p95=197.28ms`, `lag=1.63ms`.
  - *After P4.3 (single-CTE `settle_usage`, `pg_pool_size=20`/`max_overflow=12`, deduplicated Redis CB lookups):* `8` SQL statements/request (`-27.3%`, `5.76ms` warm single-req). `pg_redis_1w_t1_k1` (100 conc): `320.3 rps`, `p95=297.04ms`; `pg_redis_4w_t1_k1` (100 conc): `493.4 rps` (`+32.9%`), `p95=181.92ms`; `pg_redis_4w_t10_k50` (100 conc, 10 tenants, 50 keys): **`650.3 rps`** (`+41.7%`), `p50=104.73ms`, `p95=133.24ms`, `p99=141.81ms`, `lag=1.81ms`, `tokens_used=1664` (`expected=1664`), `reserved_tokens_after=0`.
  - *Historical 5s Multi-Tenant Benchmark (`sustained_5s_pg_redis_4w_t10_k50`, 4 workers, 100 concurrent, 10 tenants, 50 keys, mocked 10ms upstream):* Reported `3,717` measured requests and `59,536` total tokens. The total includes four warmup requests: `(3,717 + 4) × 16 = 59,536`; measured requests account for `59,472` tokens. The benchmark script now reports warmup and measured tokens, upstream dispatches, and cache hits separately. These historical throughput and latency figures were not reproduced in the current workspace.
  - A host-run 30-minute, 100-concurrency, 4-worker mocked-upstream benchmark and PostgreSQL backup/restore drill are recorded in the [P4 acceptance report](docs/P4-acceptance-report.md); this sandbox did not reproduce the live evidence. 250/500-concurrency stress, 24-hour soak, actual outage/recovery, TCP reuse, and deployment rollout remain pending P4 validation.

---

## 17. Architecture Decisions, Known Risks & Technical Debt

| ID | Decision / Risk | Trade-Off / Current Impact |
| --- | --- | --- |
| **ADR-1** | SQLite WAL + `ConnectionDAO` protocol for v1 | Zero external DB setup locally; requires Postgres + Alembic before multi-worker prod |
| **ADR-2** | Integer micro-USD accounting + `BEGIN IMMEDIATE` | Eliminates float drift and concurrent overspend when budgets are set; optional when unset |
| **ADR-3** | Local hybrid classifier (`$0` upstream cost) | Sub-millisecond routing without extra LLM calls, but ranking lacks measured eval scores |
| **Debt-1** | Name-heuristic capability scores (`capabilities.py`) | Replace with measured task benchmark evaluations (P3) |
| **Debt-2** | Interim static management keys & single-node SQLite | Migrate to OIDC/JWT RBAC (P0) and async PostgreSQL + Alembic (P4) |
| **Debt-3** | Capability-agnostic verification & explicit/embeddings parity | Add capability-specific probes (`EMBEDDING_VERIFIED`, `TOOLS_VERIFIED`, etc.) (P1) |

---

## 18. Future Architecture & Acceptance Criteria

The engineering roadmap extends [Production Router Specification](docs/production-router-spec.md) from P0–P4 into P5–P6 for the Adaptive Intelligence Layer:

| Stage | Scope | Measurable Exit Criteria |
| --- | --- | --- |
| **P0 — Security Boundary** | OIDC/JWT or full RBAC, denied-action audit, fail-closed SSRF/redirects/pinning, encrypted secret blobs, sanitized error envelopes | Cross-tenant tests deny access; forbidden providers receive zero upstream calls; unsafe config fails boot; zero secrets in errors/logs |
| **P1 — Route Correctness** | Single immutable `RouteDecision` shared across sync/stream/embeddings, verification TTL & credential invalidation, capability negotiation | Streaming and non-streaming pick identical models; stale/denied models never selected; `NO_ELIGIBLE_MODEL` before upstream |
| **P2 — Accounting** | Mandatory upper-bound reservation, fail-closed unknown pricing, `UNCERTAIN` timeout state & reconciler, provider-reported stream usage | Concurrent budget tests cannot overspend; crashes/timeouts/disconnects reconcile cleanly; zero duplicate ledger settlements |
| **P3 — Ranking Evidence** | Versioned eval corpus across all prompt genres, L1 ONNX semantic upgrade benchmark, quality-floor + weighted scoring, provider reranking | Offline eval corpus passes quality floors; zero hard-coded model-name bias; fallback caps attempts and spend |
| **P4 — Operations** | PostgreSQL + Alembic migrations, Redis outage policy, tenant fair scheduling, CI/CD, containers, readiness probes, load/soak tests & restore drills | Multi-worker failover and concurrency tests pass; migration rollback and backup restore verified |
| **P5 — Adaptive Intelligence** | Conditional deterministic/local query rewriting, lossless prompt compression, adaptive inference profiles (`fast`/`economy`/`quality`/`private`/`raw`), explainability | Rewrites preserve user constraints and skip code/JSON; rewritten text remains untrusted; `intelligence_policy` enforced |
| **P6 — Premium Optimization** | Optional response reranking (validators/judge), contextual bandit exploration, semantic caching (policy-aware) | Measurable quality/cost lift verified via offline & shadow evals with bounded latency overhead |

### Proposed Gateway Performance Targets (To Be Validated by Load Testing)

| Operation | Proposed Target (P95) |
| --- | --- |
| Rule-based intent classification (L0) | `< 2 ms` |
| Deterministic query rewriting | `< 5 ms` |
| Model candidate filtering & reranking | `< 5 ms` |
| Redis rate-limit check | `< 5 ms` |
| Local semantic classification (L1) | `< 30 ms` |
| Warm fast-path gateway overhead | `< 50 ms` |
| Local semantic-path gateway overhead | `< 100 ms` |
| Additional upstream LLM calls in default routing | `0` |
