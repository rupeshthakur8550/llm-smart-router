# P4.5 Database Profiling Report

Date: 2027-01-01 | Branch: `p4.5/database-efficiency-production-audit` | Baseline: `p4.4/perf-security-recovery-hardening` (`a0b0539`)

## 1. Per-Request SQL Statement Trace (Live PostgreSQL)

Traced via SQLAlchemy `before_cursor_execute` / `after_cursor_execute` hooks on a warm `/v1/chat/completions` request:

| # | Category | Statement (Normalized) | Measured Time (ms) | Optimization Action |
|---:|---|---|---:|---|
| 01 | Auth & Key | `SELECT * FROM virtual_keys WHERE key_hash = %(h)s` | 0.246 | Keep (indexed lookup) |
| 02 | Tenant/Proj Auth | `SELECT * FROM tenants WHERE id = %(id)s` | 0.176 | **Merged** with #03 into `get_tenant_project_active()` |
| 03 | Tenant/Proj Auth | `SELECT * FROM projects WHERE id = %(id)s AND ...` | 0.163 | **Merged** with #02 |
| 04 | Policy Hierarchy | `SELECT * FROM policy_scopes WHERE scope_type = 'platform' ...` | 0.157 | **Merged** with #05, #06 into `get_policy_scopes_batch()` |
| 05 | Policy Hierarchy | `SELECT * FROM policy_scopes WHERE scope_type = 'tenant' ...` | 0.141 | **Merged** with #04, #06 |
| 06 | Policy Hierarchy | `SELECT * FROM policy_scopes WHERE scope_type = 'project' ...` | 0.146 | **Merged** with #04, #05 |
| 07 | Model Routing | `SELECT c.* FROM llm_connections c JOIN llm_models m ...` | 0.254 | Keep |
| 08 | Eligibility Check | `SELECT * FROM tenants WHERE id = %(id)s` | 0.141 | Candidate for future request-scoped memoization |
| 09 | Eligibility Check | `SELECT * FROM projects WHERE id = %(id)s ...` | 0.158 | Candidate for future request-scoped memoization |
| 10 | Eligibility Check | `SELECT * FROM llm_models WHERE connection_id = %(cid)s ...` | 0.159 | Keep |
| 11 | Capability Check | `SELECT * FROM model_capability_verifications ...` | 0.157 | Keep |
| 12 | Billing Reserve | `SELECT * FROM virtual_keys WHERE id = %(id)s FOR UPDATE` | 0.175 | Keep (strict budget lock) |
| 13 | Billing Reserve | `UPDATE virtual_keys SET reserved_cost_micro_usd = ...` | 0.113 | Keep (same txn as #12, #14) |
| 14 | Billing Reserve | `INSERT INTO usage_reservations (...)` | 0.124 | Keep |
| 15 | Dispatch State | `UPDATE usage_reservations SET status = 'IN_FLIGHT' ...` | 0.187 | Keep |
| 16 | Billing Settle | `WITH vk AS (... FOR UPDATE), res AS (UPDATE ...), ins AS (INSERT INTO usage_logs ...)` | 0.413 | Already single-CTE atomic settlement |

**Baseline totals:** `16` statements (`2.91 ms` SQL) for explicit model; `22` statements for `model="auto"` in `benchmark_gateway.py`.  
**Post-optimization totals:** `13` statements (`2.99 ms` SQL) for explicit model; `19` statements for `model="auto"` (**3 SQL round-trips eliminated per request**).
