-- P3.2: Model Benchmark Registry (task-specific quality and operational evidence)

CREATE TABLE IF NOT EXISTS model_benchmark_results (
    id TEXT PRIMARY KEY,
    model_id TEXT NOT NULL,
    model_version TEXT NOT NULL DEFAULT 'v1',
    connection_id TEXT NOT NULL DEFAULT '',
    task_type TEXT NOT NULL,
    complexity_level TEXT NOT NULL DEFAULT 'medium',
    dataset_version TEXT NOT NULL,
    evaluation_version TEXT NOT NULL,
    quality_score DOUBLE PRECISION NOT NULL,
    confidence_lower_bound DOUBLE PRECISION NOT NULL,
    sample_count INTEGER NOT NULL,
    success_rate DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    schema_compliance_rate DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    constraint_preservation_rate DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    input_tokens_avg INTEGER NOT NULL DEFAULT 0,
    output_tokens_avg INTEGER NOT NULL DEFAULT 0,
    cost_micro_usd_avg BIGINT NOT NULL DEFAULT 0,
    latency_p50_ms INTEGER NOT NULL DEFAULT 0,
    latency_p95_ms INTEGER NOT NULL DEFAULT 0,
    evaluated_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    UNIQUE (model_id, model_version, connection_id, task_type, complexity_level, dataset_version)
);

CREATE INDEX IF NOT EXISTS idx_mbr_model_task
    ON model_benchmark_results (model_id, task_type, status);
