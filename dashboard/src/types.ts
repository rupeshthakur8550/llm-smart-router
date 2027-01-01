export interface OverviewResponse {
  window_hours: number;
  kpis: {
    total_requests: number;
    success_count: number;
    error_count: number;
    success_rate_pct: number;
    total_tokens: number;
    actual_cost_usd: number;
    reserved_cost_usd: number;
    cache_hit_rate_pct: number;
    active_callers: number;
    latency_p50_ms: number;
    latency_p95_ms: number;
    latency_p99_ms: number;
  };
  tier_breakdown: Array<{ tier: string; count: number }>;
  top_models: Array<{ model: string; requests: number; tokens: number; cost_usd: number }>;
  timeseries: Array<{ bucket: string; requests: number; errors: number; cost_usd: number }>;
  reservation_states: Record<string, number>;
  langfuse: { configured: boolean; host: string };
}

export interface CallerRecord {
  virtual_key_id: string;
  key_name: string;
  key_prefix: string;
  tenant_id: string;
  project_id: string;
  user_id: string;
  is_active: boolean;
  revoked_at: string | null;
  requests: number;
  errors: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cost_used_usd: number;
  max_cost_usd: number | null;
  reserved_cost_usd: number;
  tokens_used: number;
  max_tokens_budget: number | null;
  rpm_limit: number | null;
  top_model: string | null;
  model_breakdown: Record<string, number>;
  last_seen_at: string | null;
}

export interface TraceItem {
  timestamp: string;
  request_id: string;
  trace_id: string;
  span_id: string;
  langfuse_trace_id: string;
  tenant_id: string;
  project_id: string;
  user_id: string;
  model: string;
  provider_code: string;
  routed_task: string;
  routed_role: string;
  cache_hit: boolean;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cost_usd: number;
  latency_ms: number;
  status: string;
  source: string;
  langfuse_url: string | null;
}

export interface TraceDetailResponse {
  trace_id: string;
  telemetry: TraceItem | null;
  ledger: {
    id: string;
    request_id: string;
    tenant_id: string;
    project_id: string;
    virtual_key_id: string;
    user_id: string;
    model: string;
    provider_code: string;
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
    actual_cost_usd: number;
    status: string;
    created_at: string;
  } | null;
  langfuse: {
    configured: boolean;
    url: string;
    data: Record<string, unknown> | null;
    error: string | null;
  };
}

export interface SimulateRoutingResponse {
  intent: {
    task: string;
    domain: string;
    role: string;
    role_confidence: number;
    tier: string;
    capabilities: string[];
    suggested_max_tokens: number;
  };
  candidates: Array<{
    model_id: string;
    provider_code: string;
    connection_name: string;
    tier: string;
    verified: boolean;
    matches_tier: boolean;
  }>;
}
