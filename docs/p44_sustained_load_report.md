# P4.4 Sustained Load Test Report

Date: 2027-01-01 | Branch: `p4.4/perf-security-recovery-hardening`

## 1. Controlled 15-Second Sustained Runs (4 Workers, Live PostgreSQL + Redis, Mocked 10 ms Upstream)

*(Note: 15-second controlled runs were executed in this session to measure sustained saturation without exhausting host quotas; full 15–30 minute continuous soaks remain an ops/CI staging gate and are not claimed as completed here.)*

| Concurrency | Duration | Requests (OK / Rejected) | Throughput (RPS) | p50 (ms) | p95 (ms) | p99 (ms) | Max Loop Lag (ms) | Ledger Parity | Leaked Reservations |
|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|
| **10** | 15.003 s | 4,938 / 0 | 329.1 | 14.18 | 16.07 | 20.03 | 2.65 | `True` | 0 |
| **25** | 15.027 s | 5,917 / 0 | 393.8 | 50.37 | 60.71 | 84.20 | 7.68 | `True` | 0 |
| **50** | 15.097 s | 4,131 / 0 | 273.6 | 165.36 | 181.21 | 205.45 | 58.73 | `True` | 0 |
| **100** | 15.202 s | 4,097 / 0 | 269.5 | 355.47 | 435.97 | 482.59 | 58.24 | `True` | 0 |

## 2. Observations

- **Zero rejections & 100% ledger parity** across `19,083` total requests (`4,938 + 5,917 + 4,131 + 4,097`).
- **Zero leaked reservations** (`reserved_tokens_after = 0` on all 4 runs).
- **Optimal operating point** for 4 workers on the current sync-SQLAlchemy architecture is **~25 concurrent requests** (`393.8 RPS`, `p95 = 60.71 ms`).
