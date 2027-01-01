# P4.5 Performance Comparison Report (vs. P4.4)

Date: 2027-01-01 | Branch: `p4.5/database-efficiency-production-audit` | Baseline: `p4.4/perf-security-recovery-hardening` (`a0b0539`)

## 1. Methodology

- **Workers:** 4 Uvicorn-equivalent worker processes
- **Infrastructure:** Live PostgreSQL + Live Redis, mocked `10 ms` upstream
- **Duration:** `15` seconds per concurrency level (`10`, `25`, `50`, `100`), identical to P4.4
- **SQL Statements / Request (`model="auto"`):** Reduced from **`22`** (P4.4) to **`19`** (P4.5) via `PostgresDAO.get_policy_scopes_batch()` and `PostgresDAO.get_tenant_project_active()` (and `16` → `13` on explicit-model requests).

## 2. P4.4 vs. P4.5 Benchmark Comparison

| Concurrency | P4.4 RPS | P4.5 RPS | RPS Delta | P4.4 p50 / p95 / p99 (ms) | P4.5 p50 / p95 / p99 (ms) | P4.4 Loop Lag (ms) | P4.5 Loop Lag (ms) | Ledger Parity / Leaked |
|---:|---:|---:|---:|---|---|---:|---:|---|
| **10** | 329.1 | **327.9** | -0.4% | 14.18 / 16.07 / 20.03 | **13.47 / 18.86 / 29.03** | 2.65 | **2.66** | `True` / `0` |
| **25** | 393.8 | **440.2** | **+11.8%** | 50.37 / 60.71 / 84.20 | **44.89 / 53.72 / 58.74** | 7.68 | **2.08** | `True` / `0` |
| **50** | 273.6 | **330.8** | **+20.9%** | 165.36 / 181.21 / 205.45 | **136.28 / 156.44 / 193.65** | 58.73 | **62.68** | `True` / `0` |
| **100** | 269.5 | **312.8** | **+16.1%** | 355.47 / 435.97 / 482.59 | **305.22 / 368.63 / 403.75** | 58.24 | **58.74** | `True` / `0` |

## 3. Totals & Operational Notes

- **Total P4.5 Requests:** `21,281` (`4,924 + 6,622 + 4,982 + 4,753`), `0` rejected, `ledger_matches_keys = True`, `reserved_tokens_after = 0`.
- **Remaining Scaling Headroom:** Eliminating the remaining duplicate `tenants`/`projects` check in `_require_eligible_saved_model` and migrating to an async PostgreSQL driver (`asyncpg` / async `psycopg`) are the next structural levers if sustained traffic exceeds ~`440 RPS` per 4-worker node.
- **Staging Soak Note:** Full 15–30 minute continuous staging soaks remain an operational deployment gate before production cutover.
