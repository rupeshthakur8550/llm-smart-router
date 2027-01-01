"""Initial 11-table PostgreSQL schema.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-15
"""

from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

_DDL_PATH = Path(__file__).resolve().parents[1] / "0001_postgres_initial.sql"


def upgrade() -> None:
    sql = _DDL_PATH.read_text(encoding="utf-8")
    conn = op.get_bind()
    for stmt in sql.split(";"):
        cleaned = stmt.strip()
        if cleaned:
            conn.execute(text(cleaned))


def downgrade() -> None:
    for tbl in (
        "audit_events",
        "revocation_requests",
        "usage_logs",
        "usage_reservations",
        "virtual_keys",
        "model_capability_verifications",
        "llm_models",
        "llm_connections",
        "llm_providers",
        "projects",
        "tenants",
    ):
        op.execute(text(f"DROP TABLE IF EXISTS {tbl} CASCADE"))
