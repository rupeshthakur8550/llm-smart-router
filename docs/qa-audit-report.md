# Production QA & Adversarial Audit Report (`llm-smart-router`)

Date: 2027-01-01. Branch: `development` (verified on `fix/qa-audit-p0-p1-defects`).

## 1. Documentation vs. Codebase Discrepancy Verification (`DOC-01`–`DOC-10`)

| ID | Area | Verified Codebase Reality | Status |
| --- | --- | --- | --- |
| **DOC-01** | Database schema | Both `src/llm_playground/db/database.py` (SQLite) and `migrations/0001..0003` (PostgreSQL) define the exact same **13 tables**. Any earlier reference to 11 SQLite tables is stale. | Verified (13 tables) |
| **DOC-02** | Migrations | Alembic (`alembic.ini`, `migrations/versions/0001_initial.py` -> `0003_p4_policies.py`) is implemented and enforced at production startup (`main.py`). | Verified |
| **DOC-03** | Reservations | All keyed inference calls (`chat` sync/stream, `embeddings`) create durable `usage_reservations` rows via `GovernanceService.authorize_resolved_request()`. Only unkeyed local dev calls (`require_virtual_key=False`) omit reservations. | Verified |
| **DOC-04** | Streaming settlement | `_guarded_stream()` in `routers/completions.py` estimates output tokens from emitted deltas (`content`, `reasoning_content`, `tool_calls[*].function.arguments`) and marks `UNCERTAIN` on timeout/disconnect/error. `reconcile_uncertain_usage()` exists in both DAOs; automated background provider polling remains an ops integration item. | Verified |
| **DOC-05** | Embeddings | `InferenceService.resolve_embedding_decision()` enforces `_require_eligible_saved_model(..., capability="embeddings")`. | Verified |
| **DOC-06** | Redis failure policy | **Defect found & fixed:** `RedisTokenBucketLimiter.consume()` and `RedisConcurrencyLimiter.acquire()` previously raised raw `redis.RedisError` (500) on outage; `RedisCircuitBreaker` and `RedisTTLCache` also raised raw `RedisError`. Fixed in `helpers/redis_state.py` to fail closed (`HTTP 503` / `OPEN`) for limiters/circuit-breakers and gracefully degrade to cache-miss for `RedisTTLCache`. | Fixed & Tested |
| **DOC-07** | Management RBAC | Management auth (`helpers/auth.py`) uses static `MANAGEMENT_API_KEY` (`platform_admin`) and `TENANT_MANAGEMENT_KEYS` (`tenant_admin`), not OIDC/JWT. `developer`/`auditor` permission sets exist in `_ROLE_PERMISSIONS`, while `get_management_principal()` issues `platform_admin` and `tenant_admin`. | Verified |
| **DOC-08** | Architecture topology | Production uses PostgreSQL + Alembic + Redis (`docker-compose.yml`); SQLite is local/single-container quick-start only. | Verified |
| **DOC-09** | Load benchmarks | Host-run 30-min chat (`534,285` ok), 30-min mixed (`580,279` & `579,986` ok), `250`/`500` stress, `15s` fallback, and `10s` `--workload fairness` ran on the host against live PostgreSQL + Redis with mocked `10 ms` upstream. | Verified (mocked upstream) |
| **DOC-10** | Model routing | `eval_v1.json` has `74` curated cases across `train`/`val`/`test`; `QueryAnalyzer` cascades `L0 -> L1NgramClassifier` (with optional `onnxruntime` CPU session) and falls back to `balanced` below `0.75` confidence. | Verified |

## 2. Defects Reproduced & Fixed in This Audit Pass

1. **Redis Outage Unhandled 500s (`DOC-06`):**
   - `RedisTokenBucketLimiter.consume()`, `RedisConcurrencyLimiter.acquire()`, `RedisCircuitBreaker`, and `RedisTTLCache` in `src/llm_playground/helpers/redis_state.py` now catch `redis.RedisError` cleanly (`503` / `OPEN` fail-closed for controls; safe miss/no-op for cache).
2. **Deactivated Tenant/Project Key Acceptance (`TEN-010`):**
   - `GovernanceService.authenticate_key()` in `src/llm_playground/services/governance_service.py` now rejects deactivated tenants and deactivated projects with `HTTP 403` before routing or cache lookup.

Regression tests added in `tests/test_qa_audit_regressions.py` (`2 passed`).
