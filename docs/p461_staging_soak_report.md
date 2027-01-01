# P4.6.1 Staging Soak Report

Date: 2027-01-01 | Branch: `p4.6.1/production-gate-closure`

## 1. Completed Local Controlled Runs (15-Second Sustained, Live PostgreSQL + Redis, Mocked 10 ms Upstream)

| Concurrency | Requests (OK / Rejected) | RPS | p50 / p95 / p99 (ms) | Ledger Parity / Leaked |
|---:|---:|---:|---|---|
| **10** | 4,924 / 0 | 327.9 | 13.47 / 18.86 / 29.03 | `True` / 0 |
| **25** | 6,622 / 0 | 440.2 | 44.89 / 53.72 / 58.74 | `True` / 0 |
| **50** | 4,982 / 0 | 330.8 | 136.28 / 156.44 / 193.65 | `True` / 0 |
| **100** | 4,753 / 0 | 312.8 | 305.22 / 368.63 / 403.75 | `True` / 0 |

## 2. Continuous 15-Minute & 30-Minute Staging Soak Status

- **Status:** **NOT RUN IN LOCAL SANDBOX (OPEN OPERATIONAL GATE)**
- **Reason:** Full 15-minute and 30-minute continuous staging soaks against real external provider quotas/staging infrastructure cannot be simulated with 15-second mocked-upstream runs.
- **Required Before Production Cutover:** Execute 15-minute baseline and 30-minute sustained soak in staging with `scripts/benchmark_gateway.py --sustained-seconds 900` / `--sustained-seconds 1800` and real staging provider endpoints.
