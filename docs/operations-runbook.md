# Operations, Backup & Disaster Recovery Runbook (`llm-playground`)

## 1. Production Startup & Readiness
The checked-in `docker-compose.yml` starts PostgreSQL and Redis, runs Alembic, then starts two gateway workers. Set `POSTGRES_PASSWORD`, a matching SQLAlchemy `DATABASE_URL`, `MANAGEMENT_API_KEY`, `ENCRYPTION_KEY`, and `KEY_HASH_PEPPER` through a local secret source before running Compose. The app rejects production startup without PostgreSQL and Redis. `docker compose config --quiet` passed locally on 2026-12-15; image build and startup were blocked by Docker socket permission in this workspace.

The configured upper bound on gateway database connections is `GATEWAY_WORKERS × GATEWAY_REPLICAS × (PG_POOL_SIZE + PG_MAX_OVERFLOW)`. Production startup compares this with the server's `max_connections` minus `PG_HEADROOM_CONNECTIONS`. The checked-in Compose values are `2 × 1 × (8 + 0) = 16`, with 20 connections reserved for migrations, operations, and other clients. Update `GATEWAY_REPLICAS` whenever scaling replicas. This calculation is an admission guard, not a measurement of actual active connections.

1. **Alembic Migrations (before starting workers):**
   ```bash
   uv run alembic upgrade head
   ```
   Production workers (`ENVIRONMENT=production`) disable `auto_create_schema` and refuse startup if `alembic_version` does not match `EXPECTED_POSTGRES_SCHEMA_REVISION` (`0003_p4_policies`).
2. **Probes:**
   - `GET /health`: Liveness check (`200 ok`).
   - `GET /ready`: Readiness check verifying PostgreSQL `SELECT 1`, `alembic_version` revision match in `production`, and Redis `PING` when `REDIS_URL` is configured (`503 not_ready` if any check fails).

## 2. PostgreSQL Backup & Restore
PostgreSQL is the **authoritative financial ledger** (13 tables: tenants, projects, providers, encrypted connections, models, capability verifications, virtual keys, usage reservations, usage logs, revocation requests, audit events, model benchmark results, and policy scopes).

### Backup (`pg_dump` custom format)
`pg_dump` and `psql` require a native `postgresql://` URI. Set `PG_NATIVE_URL` for those tools; the app's `DATABASE_URL` may use the SQLAlchemy `postgresql+psycopg://` form and cannot be passed directly to `pg_dump`.
```bash
pg_dump --format=custom --no-owner --no-acl --file llmp_backup.dump "$PG_NATIVE_URL"
```

### Restore & Verification
```bash
createdb llmp_restore
pg_restore --dbname=llmp_restore --no-owner --no-acl llmp_backup.dump
psql llmp_restore -c "SELECT version_num FROM alembic_version;"
psql llmp_restore -c "SELECT COUNT(*), COALESCE(SUM(tokens_used), 0), COALESCE(SUM(cost_used_micro_usd), 0) FROM virtual_keys;"
```
Preserve `ENCRYPTION_KEY` and `KEY_HASH_PEPPER` alongside backups: without `ENCRYPTION_KEY`, encrypted provider credentials in `llm_connections` cannot be decrypted.
Compare tenant/project relationships, connections, reservation states, usage rows, audit events, and `model_benchmark_results` between the source and isolated restore. Test application `/ready` against the restored database using the same schema revision and secrets. The restore procedure above has **not** been executed in this workspace; no recovery time is established.

### SQLite-to-PostgreSQL Cutover
```bash
uv run python scripts/migrate_sqlite_to_postgres.py --sqlite-path ./llm_playground.db --postgres-url "$DATABASE_URL"
```
Runs inside a single PostgreSQL transaction (`ON CONFLICT DO NOTHING`) and verifies `virtual_keys` row count, `SUM(tokens_used)`, and `SUM(cost_used_micro_usd)` parity.

## 3. Redis Restart & Outage Behavior
Redis holds **transient coordination state only** (rate-limit token buckets, concurrency leases, circuit-breaker states, singleflight locks, and response cache).
- **Mandatory Redis Outage:** `HierarchicalRedisRateLimiter` fails closed (`HTTP 503`) rather than silently falling back to per-process limits.
- **Redis Restart Mid-Lease:** Active `RedisConcurrencyLimiter` heartbeats detect missing lease keys and cancel `owner_task`; financial cleanup runs inside `anyio.CancelScope(shield=True)` so reservations settle or release cleanly, and `expire_stale_reservations()` reconciles any `IN_FLIGHT` rows after `expires_at`.
- **Circuit Breakers After Restart:** Reconstruct from `CLOSED` state using fresh upstream telemetry; generation tokens (`probe_gen`) prevent stale `HALF_OPEN` probes from corrupting newer state.

## 4. Release and rollback

Build and pin an image tag for each release. Run `alembic upgrade head` once before starting new gateway workers; confirm `/ready` returns `200`. For a code rollback, restart workers with the previous pinned image only if that image supports the current schema revision. Do not downgrade financial tables without an independently tested migration and backup. Keep Redis unavailable requests closed to admission until coordination recovers. The checked-in Compose file is a local reproducible template; image build, migration, rollback, and restore have not been validated here.
