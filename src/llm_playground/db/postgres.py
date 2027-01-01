import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine, create_engine, text

from llm_playground.api.registry import PROVIDER_REGISTRY, ProviderSpec
from llm_playground.db.database import provider_uuid

_MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"
_MIGRATION_SQL = "\n".join(
    p.read_text(encoding="utf-8") for p in sorted(_MIGRATIONS_DIR.glob("*.sql"))
)


def _normalize_pg_url(url: str) -> str:
    if url.startswith("postgresql+"):
        return url
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    return url


EXPECTED_POSTGRES_SCHEMA_REVISION = "0003_p4_policies"


class PostgresDatabase:
    """Pooled SQLAlchemy 2.x Core connection manager for PostgreSQL."""

    def __init__(
        self,
        database_url: str,
        *,
        pool_size: int = 10,
        max_overflow: int = 5,
        pool_timeout: float = 5.0,
        statement_timeout_ms: int = 5000,
        lock_timeout_ms: int = 2000,
        auto_create_schema: bool = True,
    ) -> None:
        self.database_url = _normalize_pg_url(database_url)
        self.engine: Engine = create_engine(
            self.database_url,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_timeout=pool_timeout,
            pool_pre_ping=True,
            connect_args={
                "options": (
                    f"-c statement_timeout={statement_timeout_ms} -c lock_timeout={lock_timeout_ms}"
                )
            },
        )
        if auto_create_schema:
            self._init_schema()

    def _init_schema(self) -> None:
        with self.engine.begin() as conn:
            for stmt in _MIGRATION_SQL.split(";"):
                cleaned = stmt.strip()
                if cleaned:
                    conn.execute(text(cleaned))
            self._seed_defaults(conn)
            self._seed_providers(conn, PROVIDER_REGISTRY)

    @staticmethod
    def _seed_defaults(conn) -> None:  # type: ignore[no-untyped-def]
        now = datetime.now(UTC)
        conn.execute(
            text(
                """
                INSERT INTO tenants (id, name, is_active, created_at)
                VALUES ('default', 'Default Organization', TRUE, :now)
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {"now": now},
        )
        conn.execute(
            text(
                """
                INSERT INTO projects (id, tenant_id, name, is_active, created_at)
                VALUES ('default', 'default', 'Default Project', TRUE, :now)
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {"now": now},
        )

    @staticmethod
    def _seed_providers(conn, providers: tuple[ProviderSpec, ...]) -> None:  # type: ignore[no-untyped-def]
        for p in providers:
            conn.execute(
                text(
                    """
                    INSERT INTO llm_providers (
                        id, name, provider_code, adapter_type, default_base_url,
                        auth_type, discovery_strategy, config_schema, is_active
                    ) VALUES (
                        :id, :name, :code, :adapter, :url,
                        :auth, :disc, CAST(:schema AS jsonb), :active
                    )
                    ON CONFLICT (provider_code) DO UPDATE SET
                        name = EXCLUDED.name,
                        adapter_type = EXCLUDED.adapter_type,
                        default_base_url = EXCLUDED.default_base_url,
                        auth_type = EXCLUDED.auth_type,
                        discovery_strategy = EXCLUDED.discovery_strategy,
                        config_schema = EXCLUDED.config_schema,
                        is_active = EXCLUDED.is_active
                    """
                ),
                {
                    "id": provider_uuid(p.provider_code),
                    "name": p.name,
                    "code": p.provider_code,
                    "adapter": p.adapter_type,
                    "url": p.default_base_url,
                    "auth": p.auth_type,
                    "disc": p.discovery_strategy,
                    "schema": json.dumps(p.config_schema),
                    "active": p.is_active,
                },
            )

    def ping(self) -> bool:
        with self.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True

    def max_connections(self) -> int:
        """Read the server's actual connection limit for deployment pool budgeting."""
        with self.engine.connect() as conn:
            return int(conn.execute(text("SHOW max_connections")).scalar_one())

    def verify_schema_revision(
        self, expected: str = EXPECTED_POSTGRES_SCHEMA_REVISION
    ) -> tuple[bool, str | None]:
        """Return (matches, current_revision) by reading alembic_version."""
        try:
            with self.engine.connect() as conn:
                row = conn.execute(
                    text("SELECT version_num FROM alembic_version LIMIT 1")
                ).fetchone()
                current = str(row[0]) if row is not None else None
                return current == expected, current
        except Exception:
            return False, None

    def close(self) -> None:
        self.engine.dispose()
