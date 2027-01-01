# Security Static-Analysis Exception Register (`ruff check src --select S`)

Date: 2027-01-01 | Baseline commit: `7d07514` | Working branch: `p4/production-readiness-gate`

`uv run ruff check src --select S` exits with code `1` and reports **10 findings**. This scan is **not** a zero-finding pass; each finding is triaged below with its justification, compensating controls, and remediation/review requirement.

| # | Rule | Location | Finding Summary | Risk | Justification & Compensating Controls | Remediation / Review Requirement |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `S104` | `src/llm_playground/config.py:24` | Default `host: str = "0.0.0.0"` | Low (Config) | Standard container bind address for FastAPI/Uvicorn inside Docker; external exposure is controlled by reverse proxy / network policy. | Production deployments must place the gateway behind a TLS-terminating ingress/LB and restrict direct port exposure. |
| 2 | `S104` | `src/llm_playground/helpers/security.py:129` | Literal `"0.0.0.0"` in SSRF blocklist | None (False Positive) | `"0.0.0.0"` is listed in the **blocked** loopback/unspecified host set to reject SSRF targets, not as a bind address. | Keep in SSRF blocklist; review if blocklist is refactored. |
| 3 | `S311` | `src/llm_playground/dao/postgres_dao.py:226` | `random.uniform(0.0, 0.01)` backoff jitter | None (Non-crypto) | Used solely for deadlock/serialization retry jitter (`40P01`/`40001`), not for tokens, keys, or security-sensitive randomness. | Acceptable as-is; keep `secrets` exclusively for keys/tokens. |
| 4 | `S608` | `src/llm_playground/dao/sqlite_dao.py:542` | `IN ({placeholders})` in capability lookup | Low (Reviewed) | `placeholders` is generated strictly from `",".join("?" for _ in connection_ids)`; all values are bound as SQLite `?` parameters. | Verify parameterized binding on any future query edits. |
| 5 | `S608` | `src/llm_playground/dao/sqlite_dao.py:1051` | `WHERE {where}` in `usage_reservations` select | Low (Reviewed) | `clauses` are hardcoded static column predicates (`"id = ?"`, `"status = ?"`) with parameterized `params`. | Never interpolate user-controlled strings into `clauses`. |
| 6 | `S608` | `src/llm_playground/dao/sqlite_dao.py:1059` | `WHERE {where}` in `usage_reservations` update | Low (Reviewed) | Same static `clauses` list and parameterized `params` as #5. | Same as #5. |
| 7 | `S608` | `src/llm_playground/dao/sqlite_dao.py:1077` | `tenant_clause` in `reset_usage` | Low (Reviewed) | `tenant_clause` is either `""` or `" AND tenant_id = ?"` with `tenant_id` passed as a bound parameter. | Same as #5. |
| 8 | `S608` | `src/llm_playground/db/migrate.py:81` | `INSERT INTO {table} ({col_list}) ...` | Low (Reviewed) | `table` and `cols` come strictly from internal hardcoded migration table allowlist/schema metadata; row values are bound via `:col` named parameters. | Restrict `migrate.py` to trusted CLI/startup migration execution only. |
| 9 | `S105` | `src/llm_playground/helpers/redis_state.py:15` | `_TOKEN_BUCKET_REFUND_LUA = """..."""` | None (False Positive) | Variable name contains `TOKEN` (`_TOKEN_BUCKET_REFUND_LUA`), triggering hardcoded-password heuristic; value is a Redis Lua script, not a credential. | Acceptable; no secret material present. |
| 10 | `S105` | `src/llm_playground/helpers/redis_state.py:69` | `_TOKEN_BUCKET_LUA = """..."""` | None (False Positive) | Same heuristic on `_TOKEN_BUCKET_LUA`; value is a Redis Lua token-bucket script, not a credential. | Acceptable; no secret material present. |
