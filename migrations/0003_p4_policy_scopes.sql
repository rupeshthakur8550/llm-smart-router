-- P4: Platform, Tenant, and Project Policy Scopes

CREATE TABLE IF NOT EXISTS policy_scopes (
    scope_type TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    allowed_models JSONB,
    allowed_providers JSONB,
    allowed_routing_profiles JSONB,
    max_input_tokens INTEGER,
    max_output_tokens INTEGER,
    max_cost_micro_usd BIGINT,
    force_prompt_policy TEXT,
    allow_caching BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (scope_type, scope_id)
);
