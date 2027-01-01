# P4.4 Performance Bottleneck Investigation Report

Date: 2027-01-01 | Branch: `p4.4/perf-security-recovery-hardening` | Baseline: `p4.3/distributed-prod-validation` (`6cd3fc6`)

## 1. Measured Component Latencies

| Component | Measured Latency | Notes |
|---|---|---|
| **Redis Lua Token Bucket (`RedisTokenBucketLimiter`)** | `0.387 ms` / op | Sub-millisecond; not saturated |
| **Redis Circuit Breaker (`RedisCircuitBreaker`)** | `0.101 ms` / op | Sub-millisecond; not saturated |
| **PostgreSQL Single `SELECT 1`** | `0.400 ms` / op | Sync `psycopg` pool |
| **Warm Single Request (End-to-End Gateway)** | `10.75 – 13.59 ms` | **`22` synchronous SQL statements** per request |
| **Worker Process RSS (baseline)** | `79.1 MB` | Bounded |

## 2. Root Cause of Throughput Saturation (Concurrency 25 → 50)

In 4-worker live PostgreSQL + Redis runs:
- **Concurrency 25:** `393.8 RPS`, `p50 = 50.37 ms`, `max_event_loop_lag_ms = 7.68 ms`
- **Concurrency 50:** `273.6 RPS`, `p50 = 165.36 ms`, `max_event_loop_lag_ms = 58.73 ms` (**7.6×** jump in event-loop lag)
- **Concurrency 100:** `269.5 RPS`, `p50 = 355.47 ms`, `max_event_loop_lag_ms = 58.24 ms`

**Primary Bottleneck:** Each inference request executes **`22` synchronous SQLAlchemy statements** via `asyncio.to_thread` against the synchronous `psycopg` connection pool, plus row-level lock contention on `virtual_keys` during `reserve_budget` and `settle_usage`. Above ~25 concurrent requests (6–7 per worker), `asyncio.to_thread` / DB pool checkout and row-lock serialization saturate throughput at ~`270–280 RPS`, turning additional concurrency directly into queue wait time (`p50` scales linearly from `50 ms` → `165 ms` → `355 ms`).
