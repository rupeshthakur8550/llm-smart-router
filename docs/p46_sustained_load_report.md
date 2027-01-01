# P4.6 Sustained Load & Staging Validation Report

Date: 2027-01-01 | Branch: `p4.6/production-security-operational-readiness`

## 1. Verified Benchmarks (Live PostgreSQL + Redis, 4 Workers, Mocked 10 ms Upstream)

Latest P4.5/P4.6 15-second sustained benchmarks (`19` SQL statements/request):

| Concurrency | Duration | Requests (OK / Rejected) | RPS | p50 / p95 / p99 (ms) | Max Loop Lag (ms) | Ledger Parity / Leaked |
|---:|---:|---:|---:|---|---|---|
| **10** | 15.017 s | 4,924 / 0 | 327.9 | 13.47 / 18.86 / 29.03 | 2.66 | `True` / 0 |
| **25** | 15.042 s | 6,622 / 0 | 440.2 | 44.89 / 53.72 / 58.74 | 2.08 | `True` / 0 |
| **50** | 15.060 s | 4,982 / 0 | 330.8 | 136.28 / 156.44 / 193.65 | 62.68 | `True` / 0 |
| **100** | 15.195 s | 4,753 / 0 | 312.8 | 305.22 / 368.63 / 403.75 | 58.74 | `True` / 0 |

## 2. Mandatory Long-Duration Staging Gate (Open)

- **15-minute baseline & 30-minute continuous staging soak:** Not executed in this session (15-second controlled runs were executed instead). Per P4.6 acceptance criteria, production capacity is **not** extrapolated from 15-second mocked-upstream runs; the 15-minute and 30-minute staging soaks remain **OPEN** prior to production cutover.
