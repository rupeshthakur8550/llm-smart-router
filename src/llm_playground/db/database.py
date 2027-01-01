import json
import sqlite3
import threading
from datetime import UTC, datetime
from uuid import UUID, uuid5

from llm_playground.api.registry import PROVIDER_REGISTRY, ProviderSpec

_PROVIDER_NAMESPACE = UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")

_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS tenants (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    name TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id) REFERENCES tenants (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS llm_providers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    provider_code TEXT NOT NULL UNIQUE,
    adapter_type TEXT NOT NULL,
    default_base_url TEXT,
    auth_type TEXT NOT NULL,
    discovery_strategy TEXT NOT NULL,
    config_schema TEXT NOT NULL DEFAULT '{}',
    is_active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS llm_connections (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT,
    provider_id TEXT NOT NULL,
    provider_code TEXT NOT NULL,
    connection_name TEXT NOT NULL,
    base_url TEXT,
    encrypted_api_key TEXT NOT NULL DEFAULT '',
    masked_api_key TEXT NOT NULL DEFAULT '',
    additional_config TEXT NOT NULL DEFAULT '{}',
    connection_status TEXT NOT NULL DEFAULT 'unverified',
    connection_version INTEGER NOT NULL DEFAULT 1,
    last_verified_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (tenant_id) REFERENCES tenants (id),
    FOREIGN KEY (provider_id) REFERENCES llm_providers (id)
);

CREATE TABLE IF NOT EXISTS llm_models (
    id TEXT PRIMARY KEY,
    connection_id TEXT NOT NULL,
    provider_code TEXT NOT NULL,
    model_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    model_type TEXT NOT NULL DEFAULT 'chat',
    context_window INTEGER,
    capabilities TEXT NOT NULL DEFAULT '{}',
    access_status TEXT NOT NULL DEFAULT 'DISCOVERED',
    is_enabled INTEGER NOT NULL DEFAULT 1,
    metadata TEXT NOT NULL DEFAULT '{}',
    last_test_latency_ms INTEGER,
    last_tested_at TEXT,
    last_synced_at TEXT NOT NULL,
    UNIQUE (connection_id, model_id),
    FOREIGN KEY (connection_id) REFERENCES llm_connections (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS model_capability_verifications (
    id TEXT PRIMARY KEY,
    connection_id TEXT NOT NULL,
    connection_version INTEGER NOT NULL DEFAULT 1,
    model_id TEXT NOT NULL,
    capability TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'UNVERIFIED',
    verified_at TEXT,
    expires_at TEXT,
    probe_version TEXT NOT NULL DEFAULT 'v1',
    latency_ms INTEGER,
    failure_code TEXT,
    UNIQUE (connection_id, model_id, capability),
    FOREIGN KEY (connection_id) REFERENCES llm_connections (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS virtual_keys (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    project_id TEXT NOT NULL DEFAULT 'default',
    owner_user_id TEXT NOT NULL DEFAULT 'anonymous',
    name TEXT NOT NULL,
    key_prefix TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    previous_key_hash TEXT,
    previous_key_expires_at TEXT,
    allowed_models TEXT NOT NULL DEFAULT '[]',
    allowed_providers TEXT NOT NULL DEFAULT '[]',
    max_tokens_budget INTEGER,
    tokens_used INTEGER NOT NULL DEFAULT 0,
    reserved_tokens INTEGER NOT NULL DEFAULT 0,
    max_cost_micro_usd INTEGER,
    cost_used_micro_usd INTEGER NOT NULL DEFAULT 0,
    reserved_cost_micro_usd INTEGER NOT NULL DEFAULT 0,
    rpm_limit INTEGER,
    tpm_limit INTEGER,
    burst_capacity INTEGER,
    max_concurrent_requests INTEGER,
    max_input_tokens INTEGER,
    max_output_tokens INTEGER,
    per_user_rpm_limit INTEGER,
    per_user_token_budget INTEGER,
    prompt_policy TEXT NOT NULL DEFAULT 'raw',
    usage_reset_at TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    expires_at TEXT,
    revoked_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (tenant_id) REFERENCES tenants (id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES projects (tenant_id, id)
);

CREATE TABLE IF NOT EXISTS usage_reservations (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE,
    virtual_key_id TEXT NOT NULL,
    user_id TEXT NOT NULL DEFAULT 'anonymous',
    reserved_micro_usd INTEGER NOT NULL DEFAULT 0,
    reserved_tokens INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'PENDING',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    FOREIGN KEY (virtual_key_id) REFERENCES virtual_keys (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS usage_logs (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL DEFAULT '',
    tenant_id TEXT NOT NULL DEFAULT 'default',
    project_id TEXT NOT NULL DEFAULT 'default',
    virtual_key_id TEXT NOT NULL,
    user_id TEXT NOT NULL DEFAULT 'anonymous',
    model TEXT NOT NULL,
    provider_code TEXT NOT NULL DEFAULT '',
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    reserved_cost_micro_usd INTEGER NOT NULL DEFAULT 0,
    actual_cost_micro_usd INTEGER NOT NULL DEFAULT 0,
    price_version TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'success',
    created_at TEXT NOT NULL,
    FOREIGN KEY (virtual_key_id) REFERENCES virtual_keys (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS revocation_requests (
    id TEXT PRIMARY KEY,
    virtual_key_id TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    reviewed_by TEXT,
    review_notes TEXT,
    created_at TEXT NOT NULL,
    reviewed_at TEXT,
    FOREIGN KEY (virtual_key_id) REFERENCES virtual_keys (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    actor_id TEXT NOT NULL,
    action TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    before_state TEXT,
    after_state TEXT,
    request_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_benchmark_results (
    id TEXT PRIMARY KEY,
    model_id TEXT NOT NULL,
    model_version TEXT NOT NULL DEFAULT 'v1',
    connection_id TEXT NOT NULL DEFAULT '',
    task_type TEXT NOT NULL,
    complexity_level TEXT NOT NULL DEFAULT 'medium',
    dataset_version TEXT NOT NULL,
    evaluation_version TEXT NOT NULL,
    quality_score REAL NOT NULL,
    confidence_lower_bound REAL NOT NULL,
    sample_count INTEGER NOT NULL,
    success_rate REAL NOT NULL DEFAULT 1.0,
    schema_compliance_rate REAL NOT NULL DEFAULT 1.0,
    constraint_preservation_rate REAL NOT NULL DEFAULT 1.0,
    input_tokens_avg INTEGER NOT NULL DEFAULT 0,
    output_tokens_avg INTEGER NOT NULL DEFAULT 0,
    cost_micro_usd_avg INTEGER NOT NULL DEFAULT 0,
    latency_p50_ms INTEGER NOT NULL DEFAULT 0,
    latency_p95_ms INTEGER NOT NULL DEFAULT 0,
    evaluated_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    UNIQUE (model_id, model_version, connection_id, task_type, complexity_level, dataset_version)
);

CREATE TABLE IF NOT EXISTS policy_scopes (
    scope_type TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    allowed_models TEXT,
    allowed_providers TEXT,
    allowed_routing_profiles TEXT,
    max_input_tokens INTEGER,
    max_output_tokens INTEGER,
    max_cost_micro_usd INTEGER,
    force_prompt_policy TEXT,
    allow_caching INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (scope_type, scope_id)
);
"""


def provider_uuid(provider_code: str) -> str:
    """Deterministic UUIDv5 for a provider_code in llm_providers."""
    return str(uuid5(_PROVIDER_NAMESPACE, provider_code))


class Database:
    """SQLite database connection manager, schema initializer, and seeder."""

    def __init__(self, db_path: str = ":memory:") -> None:
        self.db_path = db_path
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self.lock:
            self.conn.executescript(_SCHEMA_SQL)
            self._migrate()
            self._seed_defaults()
            self._seed_providers(PROVIDER_REGISTRY)
            self.conn.commit()

    def _migrate(self) -> None:
        """Add columns introduced after a DB file was first created."""
        # ponytail: hand-rolled ALTERs; move to Alembic with the Postgres migration (P4).
        columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(virtual_keys)")}
        if "usage_reset_at" not in columns:
            self.conn.execute("ALTER TABLE virtual_keys ADD COLUMN usage_reset_at TEXT")
        conn_cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(llm_connections)")}
        if "connection_version" not in conn_cols:
            self.conn.execute(
                "ALTER TABLE llm_connections "
                "ADD COLUMN connection_version INTEGER NOT NULL DEFAULT 1"
            )

    def _seed_defaults(self) -> None:
        now = datetime.now(UTC).isoformat()
        self.conn.execute(
            """
            INSERT OR IGNORE INTO tenants (id, name, is_active, created_at)
            VALUES ('default', 'Default Organization', 1, ?)
            """,
            (now,),
        )
        self.conn.execute(
            """
            INSERT OR IGNORE INTO projects (id, tenant_id, name, is_active, created_at)
            VALUES ('default', 'default', 'Default Project', 1, ?)
            """,
            (now,),
        )

    def _seed_providers(self, providers: tuple[ProviderSpec, ...]) -> None:
        rows = [
            (
                provider_uuid(p.provider_code),
                p.name,
                p.provider_code,
                p.adapter_type,
                p.default_base_url,
                p.auth_type,
                p.discovery_strategy,
                json.dumps(p.config_schema),
                int(p.is_active),
            )
            for p in providers
        ]
        self.conn.executemany(
            """
            INSERT INTO llm_providers (
                id, name, provider_code, adapter_type, default_base_url,
                auth_type, discovery_strategy, config_schema, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(provider_code) DO UPDATE SET
                name = excluded.name,
                adapter_type = excluded.adapter_type,
                default_base_url = excluded.default_base_url,
                auth_type = excluded.auth_type,
                discovery_strategy = excluded.discovery_strategy,
                config_schema = excluded.config_schema,
                is_active = excluded.is_active
            """,
            rows,
        )

    def close(self) -> None:
        with self.lock:
            self.conn.close()
