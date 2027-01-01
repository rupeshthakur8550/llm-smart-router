"""Idempotent SQLite-to-PostgreSQL data migration preserving credentials, ledgers, and audits."""

from __future__ import annotations

import sqlite3
from datetime import datetime

from sqlalchemy import text

from llm_playground.db.postgres import PostgresDatabase

# Ordered by foreign-key dependencies (parents before children).
_TABLES: tuple[str, ...] = (
    "tenants",
    "projects",
    "llm_providers",
    "llm_connections",
    "llm_models",
    "model_capability_verifications",
    "virtual_keys",
    "usage_reservations",
    "usage_logs",
    "revocation_requests",
    "audit_events",
    "model_benchmark_results",
    "policy_scopes",
)

_BOOL_COLUMNS = frozenset({"is_active", "is_enabled"})
_TIMESTAMP_COLUMNS = frozenset(
    {
        "created_at",
        "updated_at",
        "last_verified_at",
        "verified_at",
        "expires_at",
        "revoked_at",
        "usage_reset_at",
        "reviewed_at",
    }
)


def _convert_value(col: str, val: object) -> object:
    if val is None:
        return None
    if col in _BOOL_COLUMNS:
        return bool(val)
    if col in _TIMESTAMP_COLUMNS and isinstance(val, str):
        return datetime.fromisoformat(val)
    return val


def migrate_sqlite_to_postgres(
    sqlite_path: str,
    postgres_url: str,
    *,
    auto_create_schema: bool = True,
) -> dict[str, int]:
    """Copy all 11 tables from SQLite to PostgreSQL inside a single transaction.

    Uses ON CONFLICT DO NOTHING so re-runs are idempotent. Returns per-table
    attempted row counts.
    """
    src = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    pg = PostgresDatabase(postgres_url, auto_create_schema=auto_create_schema)
    counts: dict[str, int] = {}
    try:
        src.execute("BEGIN")
        with pg.engine.begin() as pg_conn:
            for table in _TABLES:
                rows = src.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608
                counts[table] = len(rows)
                if not rows:
                    continue
                cols = list(rows[0].keys())
                col_list = ", ".join(cols)
                param_list = ", ".join(f":{c}" for c in cols)
                stmt = text(
                    f"INSERT INTO {table} ({col_list}) VALUES ({param_list}) ON CONFLICT DO NOTHING"
                )
                payload = [{c: _convert_value(c, row[c]) for c in cols} for row in rows]
                pg_conn.execute(stmt, payload)

            # Financial & row-count integrity verification
            src_vk = src.execute(
                "SELECT COUNT(*), COALESCE(SUM(tokens_used), 0), "
                "COALESCE(SUM(cost_used_micro_usd), 0) FROM virtual_keys"
            ).fetchone()
            pg_vk = pg_conn.execute(
                text(
                    "SELECT COUNT(*), COALESCE(SUM(tokens_used), 0), "
                    "COALESCE(SUM(cost_used_micro_usd), 0) FROM virtual_keys"
                )
            ).fetchone()
            if src_vk is None or pg_vk is None:
                raise RuntimeError("Failed to read virtual_keys totals during migration.")
            if int(pg_vk[0]) < int(src_vk[0]) or (
                int(pg_vk[0]) == int(src_vk[0])
                and (int(pg_vk[1]) != int(src_vk[1]) or int(pg_vk[2]) != int(src_vk[2]))
            ):
                raise RuntimeError(
                    f"Migration financial verification failed: sqlite={tuple(src_vk)}, "
                    f"postgres={tuple(pg_vk)}"
                )
        return counts
    finally:
        src.close()
        pg.close()
