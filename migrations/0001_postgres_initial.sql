-- P2.1 / P2.2 Initial PostgreSQL Schema for llm-playground
-- Mirrors the 11-table SQLite schema with composite tenant-project FK integrity and indexes.

CREATE TABLE IF NOT EXISTS tenants (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL,
    UNIQUE (tenant_id, id)
);

CREATE TABLE IF NOT EXISTS llm_providers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    provider_code TEXT NOT NULL UNIQUE,
    adapter_type TEXT NOT NULL,
    default_base_url TEXT,
    auth_type TEXT NOT NULL,
    discovery_strategy TEXT NOT NULL,
    config_schema JSONB NOT NULL DEFAULT '{}'::jsonb,
    is_active BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS llm_connections (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES tenants (id),
    user_id TEXT,
    provider_id TEXT NOT NULL REFERENCES llm_providers (id),
    provider_code TEXT NOT NULL,
    connection_name TEXT NOT NULL,
    base_url TEXT,
    encrypted_api_key TEXT NOT NULL DEFAULT '',
    masked_api_key TEXT NOT NULL DEFAULT '',
    additional_config JSONB NOT NULL DEFAULT '{}'::jsonb,
    connection_status TEXT NOT NULL DEFAULT 'unverified',
    connection_version INTEGER NOT NULL DEFAULT 1,
    last_verified_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_models (
    id TEXT PRIMARY KEY,
    connection_id TEXT NOT NULL REFERENCES llm_connections (id) ON DELETE CASCADE,
    provider_code TEXT NOT NULL,
    model_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    model_type TEXT NOT NULL DEFAULT 'chat',
    context_window INTEGER,
    capabilities JSONB NOT NULL DEFAULT '{}'::jsonb,
    access_status TEXT NOT NULL DEFAULT 'DISCOVERED',
    is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_test_latency_ms INTEGER,
    last_tested_at TIMESTAMPTZ,
    last_synced_at TIMESTAMPTZ NOT NULL,
    UNIQUE (connection_id, model_id)
);

CREATE TABLE IF NOT EXISTS model_capability_verifications (
    id TEXT PRIMARY KEY,
    connection_id TEXT NOT NULL REFERENCES llm_connections (id) ON DELETE CASCADE,
    connection_version INTEGER NOT NULL DEFAULT 1,
    model_id TEXT NOT NULL,
    capability TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'UNVERIFIED',
    verified_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ,
    probe_version TEXT NOT NULL DEFAULT 'v1',
    latency_ms INTEGER,
    failure_code TEXT,
    UNIQUE (connection_id, model_id, capability)
);

CREATE TABLE IF NOT EXISTS virtual_keys (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES tenants (id),
    project_id TEXT NOT NULL,
    owner_user_id TEXT NOT NULL DEFAULT 'anonymous',
    name TEXT NOT NULL,
    key_prefix TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    previous_key_hash TEXT,
    previous_key_expires_at TIMESTAMPTZ,
    allowed_models JSONB NOT NULL DEFAULT '[]'::jsonb,
    allowed_providers JSONB NOT NULL DEFAULT '[]'::jsonb,
    max_tokens_budget BIGINT,
    tokens_used BIGINT NOT NULL DEFAULT 0,
    reserved_tokens BIGINT NOT NULL DEFAULT 0,
    max_cost_micro_usd BIGINT,
    cost_used_micro_usd BIGINT NOT NULL DEFAULT 0,
    reserved_cost_micro_usd BIGINT NOT NULL DEFAULT 0,
    rpm_limit INTEGER,
    tpm_limit INTEGER,
    burst_capacity INTEGER,
    max_concurrent_requests INTEGER,
    max_input_tokens INTEGER,
    max_output_tokens INTEGER,
    per_user_rpm_limit INTEGER,
    per_user_token_budget BIGINT,
    prompt_policy TEXT NOT NULL DEFAULT 'raw',
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    expires_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ,
    usage_reset_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    FOREIGN KEY (tenant_id, project_id) REFERENCES projects (tenant_id, id)
);

CREATE TABLE IF NOT EXISTS usage_reservations (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE,
    virtual_key_id TEXT NOT NULL REFERENCES virtual_keys (id) ON DELETE CASCADE,
    user_id TEXT NOT NULL DEFAULT 'anonymous',
    reserved_micro_usd BIGINT NOT NULL DEFAULT 0,
    reserved_tokens BIGINT NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'PENDING',
    created_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS usage_logs (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    virtual_key_id TEXT NOT NULL REFERENCES virtual_keys (id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    model TEXT NOT NULL,
    provider_code TEXT NOT NULL DEFAULT '',
    prompt_tokens BIGINT NOT NULL DEFAULT 0,
    completion_tokens BIGINT NOT NULL DEFAULT 0,
    total_tokens BIGINT NOT NULL DEFAULT 0,
    reserved_cost_micro_usd BIGINT NOT NULL DEFAULT 0,
    actual_cost_micro_usd BIGINT NOT NULL DEFAULT 0,
    price_version TEXT NOT NULL DEFAULT '2026-12-v1',
    status TEXT NOT NULL DEFAULT 'success',
    created_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS revocation_requests (
    id TEXT PRIMARY KEY,
    virtual_key_id TEXT NOT NULL REFERENCES virtual_keys (id) ON DELETE CASCADE,
    requested_by TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    reviewed_by TEXT,
    review_notes TEXT,
    created_at TIMESTAMPTZ NOT NULL,
    reviewed_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    action TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    before_state JSONB,
    after_state JSONB,
    request_id TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_conn_tenant ON llm_connections (tenant_id);
CREATE INDEX IF NOT EXISTS idx_models_conn ON llm_models (connection_id);
CREATE INDEX IF NOT EXISTS idx_res_key_status_exp ON usage_reservations (virtual_key_id, status, expires_at);
CREATE INDEX IF NOT EXISTS idx_usage_key_user_created ON usage_logs (virtual_key_id, user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_tenant_created ON audit_events (tenant_id, created_at DESC);
