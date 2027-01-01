# Production QA & Adversarial Audit Report (`llm-smart-router`)

Date: 2027-01-01. Branch: `development` (latest commit at verification: `7898abf`).

## 1. Documentation vs. Codebase Discrepancy Report (`DOC-01`–`DOC-10`)

| ID | Area | Verified Codebase Reality | Status |
| --- | --- | --- | --- |
| **DOC-01** | Database schema | Both `src/llm_playground/db/database.py` (SQLite) and `migrations/versions/0001..0003` (PostgreSQL) define the exact same **13 tables**. Earlier references to 11 SQLite tables are stale. | Verified (13 tables) |
| **DOC-02** | Migrations | Alembic (`alembic.ini`, `migrations/versions/0001_initial.py` -> `0003_p4_policies.py`) is implemented and enforced at production startup (`main.py`). | Verified |
| **DOC-03** | Reservations | All keyed inference calls (`chat` sync/stream, `embeddings`) create durable `usage_reservations` rows via `GovernanceService.authorize_resolved_request()`. Only unkeyed local dev calls (`require_virtual_key=False`) omit reservations. | Verified |
| **DOC-04** | Streaming settlement | `_guarded_stream()` in `routers/completions.py` estimates output tokens from emitted deltas (`content`, `reasoning_content`, `tool_calls[*].function.arguments`) and marks `UNCERTAIN` on timeout/disconnect/error. `reconcile_uncertain_usage()` exists in both DAOs; automated background provider polling remains an ops integration item. | Verified |
| **DOC-05** | Embeddings | `InferenceService.resolve_embedding_decision()` enforces `_require_eligible_saved_model(..., capability="embeddings")`. | Verified |
| **DOC-06** | Redis failure policy | **Defect found & fixed:** `RedisTokenBucketLimiter.consume()`, `RedisConcurrencyLimiter.acquire()`, `RedisCircuitBreaker`, and `RedisTTLCache` previously raised raw `redis.RedisError` (500) on outage. Fixed in `helpers/redis_state.py` to fail closed (`HTTP 503` / `OPEN`) for limiters/circuit-breakers and gracefully degrade to cache-miss for `RedisTTLCache`. | Fixed & Tested |
| **DOC-07** | Management RBAC | Management auth (`helpers/auth.py`) uses static `MANAGEMENT_API_KEY` (`platform_admin`) and `TENANT_MANAGEMENT_KEYS` (`tenant_admin`), not OIDC/JWT. `developer`/`auditor` permission sets exist in `_ROLE_PERMISSIONS`, while `get_management_principal()` issues `platform_admin` and `tenant_admin`. | Verified |
| **DOC-08** | Architecture topology | Production uses PostgreSQL + Alembic + Redis (`docker-compose.yml`); SQLite is local/single-container quick-start only. | Verified |
| **DOC-09** | Load testing | Host-run 30-min chat (`534,285` ok), 30-min mixed (`580,279` & `579,986` ok), `250`/`500` stress, `15s` fallback, and `10s` `--workload fairness` ran on the host against live PostgreSQL + Redis with mocked `10 ms` upstream. | Verified (mocked upstream) |
| **DOC-10** | Model routing | `eval_v1.json` has `74` curated cases across `train`/`val`/`test`; `QueryAnalyzer` cascades `L0 -> L1NgramClassifier` (with optional `onnxruntime` CPU session) and falls back to `balanced` below `0.75` confidence. | Verified |

## 2. Automated Regression & QA Suite Coverage

In addition to the existing 34 test modules (including live PostgreSQL & Redis integration, DAO parity, chaos/recovery, streaming bounds, and security tests), the following 5 QA & Adversarial Suites were added:

| Suite | File | Scope Covered |
| --- | --- | --- |
| **Suite 1 (P0)** | `tests/test_qa_p0_auth_tenant_rbac.py` | `AUTH-001..012` (key auth, revocation, rotation grace), `TEN-001..010` (DAO/service/API multi-tenant isolation), `RBAC` 4-role matrix |
| **Suite 2 (P0)** | `tests/test_qa_p0_billing_and_security.py` | `BILL-001..022` (exact budget boundaries, concurrent race, per-user cap, reservation state machine, late reconciliation, unknown pricing) & `SEC-001..024` (SSRF IPv4/IPv6/IMDS, DNS rebinding pinning, body/SSE limits, Fernet encryption, redaction) |
| **Suite 3 (P1)** | `tests/test_qa_p1_routing_api_adapters.py` | `ROUTE-001..030` (`auto` routing, verification freshness, version invalidation, allowlists, determinism), `INT-001..012` + 200-case randomized `ProtectedSegments` property test, `API-001..015`, `EMB-001..014`, adapter contracts |
| **Suite 4 (P1)** | `tests/test_qa_p1_streaming_fallback_cache_infra.py` | `CACHE-001..014` (tenant/policy/version/temperature isolation), `CON-001..012` (bulkhead saturation & zero permit leaks), `INF-001..010` (circuit breaker state machine), `FB-001..012` (circuit-open fallback & non-retry on 400), `STR-001..014` (SSE & mid-stream errors) |
| **Suite 5 (P2)** | `tests/test_qa_p2_obs_e2e_edges_invariants.py` | `OBS-001..015` (failure-isolated OTel, low-cardinality metrics, JSON logs), E2E Scenarios A–F, `EDGE-001..025`, randomized budget/concurrency invariants |

## 3. Bug Register

1. **Redis Outage Unhandled 500s (`DOC-06`, P0):**
   - **Root cause:** `RedisTokenBucketLimiter.consume()`, `RedisConcurrencyLimiter.acquire()`, `RedisCircuitBreaker`, and `RedisTTLCache` in `src/llm_playground/helpers/redis_state.py` did not catch `redis.RedisError`.
   - **Fix:** Fail closed (`HTTP 503` / `OPEN`) on controls; degrade gracefully to cache-miss/no-op on `RedisTTLCache`.
   - **Regression:** `tests/test_qa_audit_regressions.py`.
2. **Deactivated Tenant/Project Key Acceptance (`TEN-010`, P0):**
   - **Root cause:** `GovernanceService.authenticate_key()` in `src/llm_playground/services/governance_service.py` did not verify active tenant/project status before routing/cache lookup.
   - **Fix:** Reject deactivated tenants and projects with `HTTP 403`.
   - **Regression:** `tests/test_qa_audit_regressions.py`.

## 4. Production Acceptance & Static Security Summary

- **Full `make check` (live PostgreSQL + Redis):**
  - `uv run ruff check .`: Passed (`0` errors)
  - `uv run ruff format --check .`: Passed (`118 files already formatted`)
  - `uv run pytest`: **`228 passed in 7.66s`** (`0 failed`, `0 skipped`)
- **Static security scan (`uv run ruff check src --select S`):** `10` triaged informational findings (`S104` bind/blocklist IP `0.0.0.0` in `config.py`/`security.py`, `S311` backoff jitter in `postgres_dao.py`, `S608` parameterized internal SQL fragments in `sqlite_dao.py`/`migrate.py`, `S105` Redis Lua script strings in `redis_state.py` — no confirmed vulnerabilities).
- **Remaining Ops/P3 Items:** Automated background provider-usage polling for `SETTLED_UNCERTAIN` reconciliation, live external-provider smoke test with real credentials, and Docker image build/publish verification.
