# Production Router Specification

Status: proposed implementation contract, 2026-12-13. This document describes target behavior. Existing code and the 44 passing local tests establish a functional prototype, not a production deployment.

## 1. Product boundary

The gateway accepts a tenant's virtual key, chooses an eligible provider connection and model, calls the provider, and records usage. It exposes OpenAI-compatible chat and embeddings where the adapter actually supports the requested features. It does not perform web search, execute tools, evaluate the factual quality of an answer, or guarantee lower cost merely because `model="auto"` was used.

Production success means unauthorized requests cannot reach a provider, every admitted request has bounded resource use and attributable accounting, a model is selected only from eligible connections, and failures have predictable outcomes. The router's quality and cost claims must be established by measured evaluations, not model-name guesses.

## 2. Current implementation and confirmed gaps

| Area | Implemented now | Gap to close |
| --- | --- | --- |
| Inference | Chat, SSE text streaming, embeddings, provider adapters | Streaming resolves its route again, uses default tenant context, and does not use the non-streaming circuit-breaker path. |
| Model selection | Saved-connection `auto` requires an enabled, `VERIFIED` chat model; allowlist and explicit connection are considered | The scorer has no measured profiles for the seven previously verified KodeKloud models. All four tiers choose Haiku. Verification has no expiry or invalidation after connection credentials or URL change. Explicit model and embeddings paths are not subject to the same eligibility checks. |
| Discovery | `/models` discovery and a one-token access probe | Discovery is not access, a probe is not a capability or quality test, and a single probe shape can misclassify a model that needs different parameters. Sync does not remove models no longer returned by a provider. |
| Virtual keys | Hashing, rotation, limits, reservation, usage ledger; provider allowlist checked before chat/embedding upstream calls | Optional `REQUIRE_VIRTUAL_KEY` and `TRUST_USER_ID_HEADER=true` defaults permit unsafe deployment. Some requests proceed without a reservation when both hard budgets are unset. Provider identity is not yet carried in one immutable route decision or recorded in usage. |
| Accounting | SQLite atomic reservation and settlement for bounded requests | Streaming counts serialized SSE characters rather than provider tokens, reports an upstream error event without marking the request failed, and can settle a failed stream as successful. Provider code is written as an empty string in usage calls. Pricing falls back to an estimate for unknown models. |
| Tenant security | Tenant and project fields; platform and configured tenant management keys; tenant-filtered SQLite DAO reads for tenants, connections, models, keys, and revocations; tenant-conditional writes; atomic revocation approval with its audit event | This is an interim server-configured key scheme, not OIDC/JWT RBAC. Project IDs are globally unique in the SQLite schema. A platform key intentionally retains cross-tenant authority. |
| Provider safety | URL validation, SDK timeouts and retries, local/Redis controls | Private URLs are allowed by default. DNS lookup failure during URL validation is accepted. Redirects and DNS rebinding are not continuously constrained. Provider error strings can flow to HTTP responses. Redis failure policy is unspecified. |
| Operations | Logs, OpenTelemetry hooks, `/health`, local tests, production-mode security configuration validation | No migration system, deployment manifest, CI release gate, load/soak tests, restore drill, SLOs, or production readiness checks. `system-design.md` contains intended behavior that is not implemented. |

The preceding findings are grounded in `routers/completions.py`, `services/{inference,connection,governance}_service.py`, `helpers/{query_router,security,pricing}.py`, `api/clients/`, `dao/sqlite_dao.py`, `config.py`, and the current tests. They are implementation observations, not results from a fresh live provider run.

## 3. Routing contract

### 3.1 One immutable route decision

For each request, create one `RouteDecision` before budget reservation and reuse it for cache lookup, the adapter call, streaming, settlement, and logs. Fields: request ID, tenant ID, project ID, virtual-key ID, connection ID, provider code, physical model ID, task label, prompt-policy version, capability requirements, pricing version, candidate-filter reason codes, and routing-policy version. An explicit model request uses the same eligibility checks as `auto`.

Candidate filtering is ordered and fails closed: authenticated tenant/project -> permitted provider and connection -> enabled connection and model -> fresh verified access -> chat or embedding and requested capabilities -> virtual-key allowlists -> context and output limits -> circuit/health state -> budget and price availability. Never select a model from another tenant, a different explicit connection, an unverified model, or an unknown provider because a preferred model failed. If no candidate remains, return a stable `NO_ELIGIBLE_MODEL` error before upstream work. A caller may choose a named model only if the complete route is eligible.

The `.env` provider path is a development bootstrap mode. Production startup must disable it for client inference unless it has been enrolled as a managed connection with verification, tenant ownership, and pricing.

### 3.2 Intent and capability handling

Intent classification supplies a task hint, not permission or proof of model capability. Maintain a versioned evaluation corpus for greeting, normal Q&A, summarization, JSON extraction, code, mathematics, physics, security, multilingual requests, long context, tool calls, vision, embeddings, and ambiguous prompts. Require explicit feature metadata before routing tools, JSON schema, vision, or embeddings. Model-name heuristics may rank only within verified compatible candidates and must be labeled as unmeasured estimates.

Web-search or current-information requests require an explicit retrieval product with its own authorization, source capture, cost, and citation contract. Until then, surface `WEB_RETRIEVAL_UNAVAILABLE` for requests that explicitly require a live search. A plain chat response must not be described as web-search output.

### 3.3 Ranking and fallbacks

Store per-model capability evidence, benchmark version, latency distribution, observed error rate, provider price, and evaluation score by task. Rank eligible models using a published, versioned objective: quality floor first, then predicted end-to-end cost and latency under a tenant policy. The default policy may favor the cheapest model that passes each task's quality floor; tenants may choose quality or latency priorities within budget. Do not hard-code higher scores for `gpt-6-luna`, `gpt-oss-120b`, or any other model until tested.

Record the selected model and a compact reason code. Use deterministic tie breaking. A fallback can occur only before response headers or tokens have been sent and only when the failure is known to be safe to retry. Never retry a `401`, `403`, invalid request, quota exhaustion, or partially emitted stream. Cap total attempts, latency, and possible spend across all candidates. Preserve idempotency across client retries and gateway retries.

### 3.4 Verification lifecycle

Track access state by `(connection_id, model_id, credential_version)`, with probe type, timestamp, expiry, error category, and provider request ID. Changing credentials, base URL, or provider configuration invalidates previous verification immediately. A model absent from a complete sync is disabled pending review. `RATE_LIMITED` is transient and must not be treated as verified. A model requiring a special request shape uses an adapter-specific probe. Verification jobs have concurrency and cost limits and never expose raw provider error bodies to clients.

## 4. Security and API contract

Production refuses startup unless virtual-key authentication, a non-default key pepper, persistent encryption key or managed secret source, HTTPS provider policy, and management identity configuration are present. The default for trusting caller-supplied user IDs is false. Model, connection, key, audit, and usage APIs enforce tenant/project ownership on every read and write. Management identity is derived from a verified principal; `X-Tenant-ID` and body tenant IDs are never authority by themselves. Route-level role checks now distinguish platform admin, tenant admin, developer, and auditor. The interim management-key source still issues only platform and tenant admin roles; a managed identity integration must issue developer/auditor principals. Audit denied management actions as well as mutations.

Current role policy: platform admin can administer all tenants; tenant admin can read and manage connections and keys in its tenant and read its audit events; developer can read provider/model/connection catalogs in its tenant; auditor can read provider/model catalogs, keys, usage, and audit events in its tenant. Unrecognized roles have no permissions. Creating a tenant requires platform admin. These permissions are enforced at the API boundary and covered by denied-action tests.

Provider allowlists are enforced after the route is resolved. Explicit `connection_id` must belong to the virtual key's tenant and pass provider policy. Secrets and provider response bodies are redacted from client errors and routine logs. Private provider URLs require an explicit per-tenant self-hosted policy and restricted egress; public provider URLs require HTTPS and public DNS answers at connection time. DNS resolution failure fails validation. Define redirect handling and pin or revalidate destination addresses to prevent rebinding.

Keep `/v1/chat/completions` and `/v1/embeddings` compatible where supported. Add a consistent error object `{code, message, request_id, retryable}`. Use `401` for missing/invalid credentials, `403` for policy denial, `422` for unsupported request capability, `429` for caller quota/rate limits, `502` for malformed provider response, and `503` for unavailable eligible capacity. Do not put raw provider exception text in `message`. Paginate management collections and bound filters. Document any changed default or error response as a versioned migration.

## 5. Budget, usage, and streaming contract

Every billable request has one durable reservation before its first provider attempt, with an upper bound based on the selected model's known price and a mandatory output limit. Unknown prices cannot enter a hard USD-budget route. Reserve against per-key and per-user budgets atomically. `request_id` and an idempotency key scoped to the virtual key prevent duplicate charging and duplicate provider calls where the upstream supports safe replay. Settlement is one-time and transactionally linked to the reservation. A background reconciler handles crashed workers and stale reservations with an auditable status.

Use provider-reported prompt, completion, and total tokens when present. Store `usage_source=provider|estimated|unavailable` and `price_source=catalog|provider|unknown`; never present an estimate as actual provider spend. For streaming, adapters emit normalized text and final usage events rather than preformatted SSE strings. Count output text or provider usage, not framing bytes. A stream that ends with an error is marked failed or partial, with one settlement and an explicit terminal error event. Client disconnect, timeout, and cancellation are distinct outcomes. Once output has begun, never reroute the same request.

Cache hits produce zero new provider usage but still enforce active key, tenant policy, and model eligibility. Cache keys include credential/connection identity, route and prompt-policy versions, all response-shaping request fields, and tenant/project scope. Invalidation occurs on policy, model, credential, or prompt-profile changes.

## 6. Reliability and operations

Separate connect, read, and total deadlines, including a stream idle deadline and lifetime limit. Retry only classified transient failures, with bounded exponential backoff and `Retry-After` support. Circuit breakers and concurrency permits are scoped by physical connection; they are shared across workers in production. Decide explicitly whether Redis outage fails closed for quotas or makes inference unavailable; never silently fall back to per-process limits. Expose readiness separately from liveness, including database, Redis, secret source, and routing-catalog readiness. Limit discovery and probe concurrency so management traffic cannot exhaust inference capacity.

Use PostgreSQL with migrations for multi-worker production. Keep SQLite for development and deterministic tests. Deploy with restricted egress, managed secrets, TLS, non-root process, resource limits, and version-pinned images. Instrument route candidate counts, chosen model, upstream status, retries, first-token latency, total latency, token source, price source, reservation age, and cache hit rate without logging prompts by default. Define SLOs from measured baseline traffic; alert on authorization failures, budget reconciliation failures, 5xx rate, stale verification, and provider cost drift.

## 7. Implementation stages and acceptance gates

| Stage | Work | Required acceptance evidence |
| --- | --- | --- |
| P0: security boundary | Production config gate; tenant/project authorization; provider allowlist; explicit connection checks; SSRF/egress policy; sanitized errors | Cross-tenant API and inference tests deny access; forbidden provider never receives a call; unsafe config fails startup; secrets absent from responses/logs. |
| P1: route correctness | Single `RouteDecision`; unified chat/embedding/stream eligibility; verification invalidation and expiry; strict capability checks; no eligible-model fallback | Table-driven tests across tasks and tenants; stale/denied/unsupported candidates never selected; streaming and non-streaming choose the same model; no upstream call on rejection. |
| P2: accounting | Mandatory upper-bound reservation; known pricing; exact-once settlement and recovery; normalized stream usage; cache invalidation | Concurrent budget tests cannot overspend; crash/disconnect/timeout/partial stream settle once; provider token totals match ledger; cache hit adds no provider usage. |
| P3: ranking evidence | Versioned task evals and model metadata; quality/cost/latency ranking; reason codes; safe fallback policy | Offline eval corpus includes all named genres; shadow evaluation precedes policy switch; chosen model meets per-task quality floor; fallback tests cap attempts and spend. |
| P4: operations | Postgres migrations, Redis outage policy, deployment/CI, readiness, dashboards, restore drill, load and soak tests | Multi-worker concurrency and failover tests pass; migration upgrade/rollback and backup restore are exercised; SLO dashboards and alert drills are recorded. |

Each stage requires a passing `make check`, schema/contract tests, and a review of threat and failure cases. Live-provider tests use isolated credentials and a capped budget; report provider failures separately from local test results. Promotion from one stage to the next requires evidence for that stage, not only a green unit-test count.

## 8. First implementation slice

Begin with P0 tenant authorization and provider allowlist enforcement, because a correct ranking algorithm cannot compensate for an unauthorized provider call. Provider allowlist and cross-tenant explicit connection rejection have pre-upstream tests. Production-mode security settings are validated at startup. A configured tenant management key derives tenant scope from the credential. Tenant-filtered DAO reads and two-tenant API tests cover connection, model, key, audit, project, and revocation isolation. Tenant-conditional SQL writes cover connection updates/deletes, virtual-key rotation/revocation, revocation review updates, and model probe status. A probe for an unknown model returns 404 before contacting a provider. Revocation approval commits the review, key change, and audit event in one transaction, with rollback tests for key and audit failures. Role permissions are enforced on management routes. Remaining P0 work includes a managed identity source, denied-action audit, and the security review of the interim key scheme. Then implement the immutable route decision and streaming path before changing model scores.
