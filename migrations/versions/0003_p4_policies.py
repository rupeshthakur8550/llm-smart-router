"""P4 platform, tenant, and project policy_scopes table.

Revision ID: 0003_p4_policies
Revises: 0002_p3_benchmarks
Create Date: 2026-12-16
"""

from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0003_p4_policies"
down_revision = "0002_p3_benchmarks"
branch_labels = None
depends_on = None

_DDL_PATH = Path(__file__).resolve().parents[1] / "0003_p4_policy_scopes.sql"


def upgrade() -> None:
    sql = _DDL_PATH.read_text(encoding="utf-8")
    conn = op.get_bind()
    for stmt in sql.split(";"):
        cleaned = stmt.strip()
        if cleaned:
            conn.execute(text(cleaned))


def downgrade() -> None:
    op.get_bind().execute(text("DROP TABLE IF EXISTS policy_scopes"))
