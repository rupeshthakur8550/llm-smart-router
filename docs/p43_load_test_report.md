# P4.3 Load & Recovery Test Report

Date: 2027-01-01 | Branch: `p4.3/distributed-prod-validation`

## 1. Controlled Multi-Worker Load Results (4 Workers, Live PostgreSQL + Redis, Mocked 10 ms Upstream)

| Concurrency | Duration | Succeeded / Rejected | Throughput (RPS) | p50 (ms) | p95 (ms) | p99 (ms) | Max Event-Loop Lag (ms) | Ledger Parity | Leaked Reservations |
|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|
| **10** | 3.003 s | 966 / 0 | 321.7 | 14.53 | 16.80 | 29.82 | 0.70 | `True` | 0 |
| **25** | 3.039 s | 1,137 / 0 | 374.1 | 51.82 | 75.40 | 107.73 | 1.85 | `True` | 0 |
| **50** | 3.097 s | 856 / 0 | 276.4 | 164.82 | 183.93 | 206.53 | 4.26 | `True` | 0 |
| **100** | 3.186 s | 862 / 0 | 270.5 | 351.43 | 433.69 | 491.15 | 6.06 | `True` | 0 |

## 2. Live External-Provider Latency (P4.2 100-Query Adversarial Suite)

- **Concurrency 5 (`97/100` ok, `3` upstream `502` on jailbreaks):** p50 `467.64 ms`, p95 `1405.05 ms`, p99 `2685.55 ms`.
- **Concurrency 10 (`97/100` ok, `3` upstream `502` on jailbreaks):** p50 `465.86 ms`, p95 `675.52 ms`, p99 `1633.17 ms`.
- Gateway-only overhead remains `< 15 ms` at low concurrency (`warm_single_request_ms: 10.7–12.4 ms`), so external-provider p95/p99 latency is dominated by upstream model generation (`gpt-6-luna` reasoning ~2.5–3.1 s).

## 3. Recovery Drills

- **Redis outage & recovery:** Verified fail-closed `503`/`OPEN` and automatic recovery (`test_p4_redis_outage_fail_closed_cache_degrade_and_recovery`).
- **PostgreSQL backup & restore:** Verified `pg_dump -Fc` / `pg_restore` across all 13 tables (`RESTORE_OK tables=13 restored_tenant_rows=1`).
