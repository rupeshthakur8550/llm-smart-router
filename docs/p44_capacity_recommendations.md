# P4.4 Capacity & Optimization Recommendations

Date: 2027-01-01 | Branch: `p4.4/perf-security-recovery-hardening`

## 1. Current Capacity Envelope (4 Uvicorn Workers, Sync `psycopg` Pool)

- **Sweet-spot concurrency:** `25` concurrent requests (`393.8 RPS`, `p50 = 50.37 ms`, `p95 = 60.71 ms`, `p99 = 84.20 ms`).
- **Saturation ceiling:** ~`270–280 RPS` above `50` concurrent requests due to `22` synchronous SQL statements per request and `virtual_keys` row-lock serialization.
- **PostgreSQL `max_connections` sizing:** With `4` workers × `(pool_size=20 + max_overflow=20)`, allocate `max_connections >= 200` on PostgreSQL (leaving headroom for migrations and admin connections).

## 2. Prioritized Optimization Backlog (Post-P4.4)

1. **Reduce per-request SQL round-trips (`22` → `<= 6`):** Batch virtual-key auth, tenant/project active check, connection/model eligibility, and reservation into fewer queries / single-trip CTEs.
2. **Async PostgreSQL driver (`psycopg` async / `asyncpg`):** Eliminate `asyncio.to_thread` hop and threadpool contention to remove the `7.6×` event-loop lag jump above 25 concurrency.
3. **Key-sharded / buffered usage counters:** Keep hard-budget reservations synchronous in PostgreSQL while batching non-critical audit/usage log inserts asynchronously.
4. **Ops Soak & External Provider Validation:** Run 30-minute continuous mixed soaks in staging against target `docker-compose.yml` PostgreSQL 16 + Redis before final production cutover.
