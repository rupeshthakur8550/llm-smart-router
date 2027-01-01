"""P3.2 model benchmark registry table.

Revision ID: 0002_p3_benchmarks
Revises: 0001_initial
Create Date: 2026-12-15
"""

from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0002_p3_benchmarks"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

_DDL_PATH = Path(__file__).resolve().parents[1] / "0002_p3_benchmark_registry.sql"


def upgrade() -> None:
    sql = _DDL_PATH.read_text(encoding="utf-8")
    conn = op.get_bind()
    for stmt in sql.split(";"):
        cleaned = stmt.strip()
        if cleaned:
            conn.execute(text(cleaned))


def downgrade() -> None:
    op.get_bind().execute(text("DROP TABLE IF EXISTS model_benchmark_results"))
