from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from llm_playground.config import get_settings
from llm_playground.helpers.auth import require_management_permission, tenant_scope
from llm_playground.helpers.query_router import classify_query_intent, infer_model_tier
from llm_playground.routers.deps import DaoDep, ManagementPrincipalDep, ObservabilityDep

router = APIRouter(prefix="/api/v1/admin", tags=["Admin Analytics"])


def _resolve_tenant_scope(principal: Any, requested_tenant: str | None) -> str | None:
    scope = tenant_scope(principal)
    if scope is not None and requested_tenant is not None and requested_tenant != scope:
        raise HTTPException(status_code=404, detail="Resource not found.")
    return scope or requested_tenant


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round((pct / 100.0) * (len(sorted_vals) - 1)))))
    return round(sorted_vals[idx], 2)


class RouteSimulateRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=16000)
    tenant_id: str | None = None


@router.get("/overview")
def get_admin_overview(
    dao: DaoDep,
    principal: ManagementPrincipalDep,
    obs: ObservabilityDep,
    tenant_id: str | None = Query(default=None),
    window_hours: int = Query(default=24, ge=1, le=720),
) -> dict[str, Any]:
    """Return executive KPIs, time-series buckets, tier mix, and reservation health."""
    require_management_permission(principal, "audit.read")
    eff_tenant = _resolve_tenant_scope(principal, tenant_id)
    cutoff = datetime.now(UTC) - timedelta(hours=window_hours)

    logs = [
        log
        for log in dao.list_usage_logs_filtered(tenant_id=eff_tenant, limit=2000)
        if log.created_at >= cutoff
    ]
    traces = obs.get_recent_traces(tenant_id=eff_tenant, limit=1000)
    keys = dao.list_virtual_keys(tenant_id=eff_tenant)
    reservations = dao.list_reservation_summaries(tenant_id=eff_tenant, limit=500)

    total_requests = len(logs) or len(traces)
    success_count = (
        sum(1 for log in logs if log.status == "success")
        if logs
        else sum(1 for t in traces if t.get("status") == "success")
    )
    error_count = max(0, total_requests - success_count)
    total_tokens = (
        sum(log.total_tokens for log in logs)
        if logs
        else sum(int(t.get("total_tokens") or 0) for t in traces)
    )
    actual_cost_micro = sum(log.actual_cost_micro_usd for log in logs)
    reserved_cost_micro = sum(k.reserved_cost_micro_usd for k in keys)

    cache_hits = sum(1 for t in traces if t.get("cache_hit"))
    cache_hit_rate = round((cache_hits / len(traces)) * 100.0, 2) if traces else 0.0

    latencies = sorted(float(t.get("latency_ms") or 0.0) for t in traces if t.get("latency_ms"))

    tier_counts: dict[str, int] = defaultdict(int)
    model_stats: dict[str, dict[str, Any]] = {}
    for log in logs:
        tier = infer_model_tier(log.model)
        tier_counts[tier] += 1
        entry = model_stats.setdefault(
            log.model, {"model": log.model, "requests": 0, "tokens": 0, "cost_usd": 0.0}
        )
        entry["requests"] += 1
        entry["tokens"] += log.total_tokens
        entry["cost_usd"] = round(entry["cost_usd"] + (log.actual_cost_micro_usd / 1_000_000.0), 6)

    if not logs and traces:
        for t in traces:
            m = str(t.get("model") or "unknown")
            tier_counts[infer_model_tier(m)] += 1
            entry = model_stats.setdefault(
                m, {"model": m, "requests": 0, "tokens": 0, "cost_usd": 0.0}
            )
            entry["requests"] += 1
            entry["tokens"] += int(t.get("total_tokens") or 0)

    buckets: dict[str, dict[str, Any]] = {}
    use_fine_buckets = window_hours <= 24
    if logs:
        if use_fine_buckets:
            # 5-minute buckets over the active span (at least 35 mins) so curves render smoothly
            latest_ts = max(log.created_at.astimezone(UTC) for log in logs)
            earliest_ts = min(log.created_at.astimezone(UTC) for log in logs)
            span_start = min(earliest_ts, latest_ts - timedelta(minutes=35))
            cursor = span_start.replace(
                minute=(span_start.minute // 5) * 5, second=0, microsecond=0
            )
            end_dt = latest_ts.replace(minute=(latest_ts.minute // 5) * 5, second=0, microsecond=0)
            while cursor <= end_dt:
                bkey = cursor.strftime("%H:%M")
                buckets[bkey] = {"bucket": bkey, "requests": 0, "errors": 0, "cost_usd": 0.0}
                cursor += timedelta(minutes=5)
        for log in logs:
            dt = log.created_at.astimezone(UTC)
            bkey = (
                dt.replace(minute=(dt.minute // 5) * 5, second=0, microsecond=0).strftime("%H:%M")
                if use_fine_buckets
                else dt.strftime("%m-%d %H:00")
            )
            b = buckets.setdefault(
                bkey, {"bucket": bkey, "requests": 0, "errors": 0, "cost_usd": 0.0}
            )
            b["requests"] += 1
            if log.status != "success":
                b["errors"] += 1
            b["cost_usd"] = round(b["cost_usd"] + (log.actual_cost_micro_usd / 1_000_000.0), 6)

    res_states: dict[str, int] = defaultdict(int)
    for r in reservations:
        res_states[str(r.get("status") or "UNKNOWN")] += 1

    active_callers = len({(log.virtual_key_id, log.user_id) for log in logs}) or len(keys)

    return {
        "window_hours": window_hours,
        "kpis": {
            "total_requests": total_requests,
            "success_count": success_count,
            "error_count": error_count,
            "success_rate_pct": round((success_count / total_requests) * 100.0, 2)
            if total_requests
            else 100.0,
            "total_tokens": total_tokens,
            "actual_cost_usd": round(actual_cost_micro / 1_000_000.0, 6),
            "reserved_cost_usd": round(reserved_cost_micro / 1_000_000.0, 6),
            "cache_hit_rate_pct": cache_hit_rate,
            "active_callers": active_callers,
            "latency_p50_ms": _percentile(latencies, 50),
            "latency_p95_ms": _percentile(latencies, 95),
            "latency_p99_ms": _percentile(latencies, 99),
        },
        "tier_breakdown": [{"tier": k, "count": v} for k, v in sorted(tier_counts.items())],
        "top_models": sorted(model_stats.values(), key=lambda x: x["requests"], reverse=True)[:8],
        "timeseries": sorted(buckets.values(), key=lambda x: x["bucket"]),
        "reservation_states": dict(res_states),
        "langfuse": {
            "configured": obs.langfuse_configured,
            "host": obs.langfuse_host,
        },
    }


@router.get("/callers")
def list_callers(
    dao: DaoDep,
    principal: ManagementPrincipalDep,
    tenant_id: str | None = Query(default=None),
    search: str | None = Query(default=None),
) -> dict[str, Any]:
    """Return aggregated caller usage, budgets, and key metadata across tenants/projects/users."""
    require_management_permission(principal, "audit.read")
    eff_tenant = _resolve_tenant_scope(principal, tenant_id)

    keys = {k.id: k for k in dao.list_virtual_keys(tenant_id=eff_tenant)}
    logs = dao.list_usage_logs_filtered(tenant_id=eff_tenant, limit=2000)

    caller_map: dict[tuple[str, str], dict[str, Any]] = {}
    for k in keys.values():
        key_tuple = (str(k.id), k.owner_user_id or "anonymous")
        caller_map[key_tuple] = {
            "virtual_key_id": str(k.id),
            "key_name": k.name,
            "key_prefix": k.key_prefix,
            "tenant_id": k.tenant_id,
            "project_id": k.project_id,
            "user_id": k.owner_user_id or "anonymous",
            "is_active": k.is_active and k.revoked_at is None,
            "revoked_at": k.revoked_at.isoformat() if k.revoked_at else None,
            "requests": 0,
            "errors": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "cost_used_usd": round(k.cost_used_micro_usd / 1_000_000.0, 6),
            "max_cost_usd": round(k.max_cost_micro_usd / 1_000_000.0, 6)
            if k.max_cost_micro_usd is not None
            else None,
            "reserved_cost_usd": round(k.reserved_cost_micro_usd / 1_000_000.0, 6),
            "tokens_used": k.tokens_used,
            "max_tokens_budget": k.max_tokens_budget,
            "rpm_limit": k.rpm_limit,
            "models": defaultdict(int),
            "last_seen_at": None,
        }

    for log in logs:
        key_tuple = (str(log.virtual_key_id), log.user_id)
        k = keys.get(log.virtual_key_id)
        if key_tuple not in caller_map:
            caller_map[key_tuple] = {
                "virtual_key_id": str(log.virtual_key_id),
                "key_name": k.name if k else "unknown",
                "key_prefix": k.key_prefix if k else "unknown",
                "tenant_id": log.tenant_id,
                "project_id": log.project_id,
                "user_id": log.user_id,
                "is_active": bool(k and k.is_active and k.revoked_at is None),
                "revoked_at": k.revoked_at.isoformat() if k and k.revoked_at else None,
                "requests": 0,
                "errors": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "cost_used_usd": round(k.cost_used_micro_usd / 1_000_000.0, 6) if k else 0.0,
                "max_cost_usd": round(k.max_cost_micro_usd / 1_000_000.0, 6)
                if k and k.max_cost_micro_usd is not None
                else None,
                "reserved_cost_usd": round(k.reserved_cost_micro_usd / 1_000_000.0, 6)
                if k
                else 0.0,
                "tokens_used": k.tokens_used if k else 0,
                "max_tokens_budget": k.max_tokens_budget if k else None,
                "rpm_limit": k.rpm_limit if k else None,
                "models": defaultdict(int),
                "last_seen_at": None,
            }
        entry = caller_map[key_tuple]
        entry["requests"] += 1
        if log.status != "success":
            entry["errors"] += 1
        entry["prompt_tokens"] += log.prompt_tokens
        entry["completion_tokens"] += log.completion_tokens
        entry["total_tokens"] += log.total_tokens
        entry["models"][log.model] += 1
        ts = log.created_at.isoformat()
        if entry["last_seen_at"] is None or ts > entry["last_seen_at"]:
            entry["last_seen_at"] = ts

    results: list[dict[str, Any]] = []
    q = (search or "").strip().lower()
    for entry in caller_map.values():
        models_dict = dict(entry.pop("models"))
        top_model = max(models_dict.items(), key=lambda item: item[1])[0] if models_dict else None
        entry["top_model"] = top_model
        entry["model_breakdown"] = models_dict
        if q:
            haystack = (
                f"{entry['tenant_id']} {entry['project_id']} {entry['user_id']} "
                f"{entry['key_name']} {entry['key_prefix']} {top_model or ''}"
            ).lower()
            if q not in haystack:
                continue
        results.append(entry)

    results.sort(key=lambda x: (x["requests"], x["cost_used_usd"]), reverse=True)
    return {"callers": results, "total": len(results)}


@router.get("/traces")
def list_traces(
    dao: DaoDep,
    principal: ManagementPrincipalDep,
    obs: ObservabilityDep,
    tenant_id: str | None = Query(default=None),
    model: str | None = Query(default=None),
    status: str | None = Query(default=None),
    search: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    """Return merged live trace telemetry + durable usage ledger entries."""
    require_management_permission(principal, "audit.read")
    eff_tenant = _resolve_tenant_scope(principal, tenant_id)

    live_traces = obs.get_recent_traces(tenant_id=eff_tenant, limit=limit)
    live_by_req = {str(t.get("request_id")): t for t in live_traces if t.get("request_id")}

    logs = dao.list_usage_logs_filtered(tenant_id=eff_tenant, limit=limit)
    merged: list[dict[str, Any]] = []
    seen_req_ids: set[str] = set()

    for t in live_traces:
        req_id = str(t.get("request_id") or "")
        if req_id:
            seen_req_ids.add(req_id)
        trace_id = str(t.get("trace_id") or req_id)
        merged.append(
            {
                **t,
                "cost_usd": 0.0,
                "provider_code": "",
                "source": "live_telemetry",
                "langfuse_url": f"{obs.langfuse_host.rstrip('/')}/trace/{trace_id}"
                if obs.langfuse_configured and trace_id
                else None,
            }
        )

    for log in logs:
        if log.request_id and log.request_id in seen_req_ids:
            for item in merged:
                if item.get("request_id") == log.request_id:
                    item["cost_usd"] = round(log.actual_cost_micro_usd / 1_000_000.0, 6)
                    item["provider_code"] = log.provider_code
                    break
            continue
        live = live_by_req.get(log.request_id, {})
        trace_id = str(live.get("trace_id") or log.request_id or log.id)
        merged.append(
            {
                "timestamp": log.created_at.isoformat(),
                "request_id": log.request_id or str(log.id),
                "trace_id": trace_id,
                "span_id": live.get("span_id", ""),
                "langfuse_trace_id": trace_id,
                "tenant_id": log.tenant_id,
                "project_id": log.project_id,
                "user_id": log.user_id,
                "model": log.model,
                "provider_code": log.provider_code,
                "routed_task": live.get("routed_task") or infer_model_tier(log.model),
                "routed_role": live.get("routed_role") or "general_assistant",
                "cache_hit": bool(live.get("cache_hit", False)),
                "prompt_tokens": log.prompt_tokens,
                "completion_tokens": log.completion_tokens,
                "total_tokens": log.total_tokens,
                "cost_usd": round(log.actual_cost_micro_usd / 1_000_000.0, 6),
                "latency_ms": float(live.get("latency_ms") or 0.0),
                "status": log.status,
                "source": "usage_ledger",
                "langfuse_url": f"{obs.langfuse_host.rstrip('/')}/trace/{trace_id}"
                if obs.langfuse_configured and trace_id
                else None,
            }
        )

    q = (search or "").strip().lower()
    filtered: list[dict[str, Any]] = []
    for item in merged:
        if model and item.get("model") != model:
            continue
        if status and item.get("status") != status:
            continue
        if q:
            haystack = (
                f"{item.get('trace_id', '')} {item.get('request_id', '')} "
                f"{item.get('tenant_id', '')} {item.get('project_id', '')} "
                f"{item.get('user_id', '')} {item.get('model', '')} "
                f"{item.get('routed_task', '')} {item.get('routed_role', '')}"
            ).lower()
            if q not in haystack:
                continue
        filtered.append(item)

    filtered.sort(key=lambda x: str(x.get("timestamp") or ""), reverse=True)
    return {
        "traces": filtered[:limit],
        "langfuse_configured": obs.langfuse_configured,
        "langfuse_host": obs.langfuse_host,
    }


@router.get("/traces/{trace_id}")
async def get_trace_detail(
    trace_id: str,
    dao: DaoDep,
    principal: ManagementPrincipalDep,
    obs: ObservabilityDep,
) -> dict[str, Any]:
    """Return detailed trace metadata and proxy Langfuse trace observations if configured."""
    require_management_permission(principal, "audit.read")
    eff_tenant = tenant_scope(principal)

    live_match = next(
        (
            t
            for t in obs.get_recent_traces(tenant_id=eff_tenant, limit=1000)
            if t.get("trace_id") == trace_id or t.get("request_id") == trace_id
        ),
        None,
    )
    log_match = next(
        (
            log
            for log in dao.list_usage_logs_filtered(tenant_id=eff_tenant, limit=1000)
            if log.request_id == trace_id or str(log.id) == trace_id
        ),
        None,
    )

    if live_match is None and log_match is None:
        raise HTTPException(status_code=404, detail="Trace not found.")

    settings = get_settings()
    langfuse_data: dict[str, Any] | None = None
    langfuse_error: str | None = None

    if settings.langfuse_public_key and settings.langfuse_secret_key:
        url = f"{settings.langfuse_host.rstrip('/')}/api/public/traces/{trace_id}"
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                resp = await client.get(
                    url,
                    auth=(settings.langfuse_public_key, settings.langfuse_secret_key),
                )
                if resp.status_code == 200:
                    langfuse_data = resp.json()
                else:
                    langfuse_error = f"Langfuse returned HTTP {resp.status_code}"
        except Exception as exc:
            langfuse_error = f"Langfuse unreachable: {type(exc).__name__}"

    return {
        "trace_id": trace_id,
        "telemetry": live_match,
        "ledger": {
            "id": str(log_match.id),
            "request_id": log_match.request_id,
            "tenant_id": log_match.tenant_id,
            "project_id": log_match.project_id,
            "virtual_key_id": str(log_match.virtual_key_id),
            "user_id": log_match.user_id,
            "model": log_match.model,
            "provider_code": log_match.provider_code,
            "prompt_tokens": log_match.prompt_tokens,
            "completion_tokens": log_match.completion_tokens,
            "total_tokens": log_match.total_tokens,
            "actual_cost_usd": round(log_match.actual_cost_micro_usd / 1_000_000.0, 6),
            "status": log_match.status,
            "created_at": log_match.created_at.isoformat(),
        }
        if log_match
        else None,
        "langfuse": {
            "configured": bool(settings.langfuse_public_key and settings.langfuse_secret_key),
            "url": f"{settings.langfuse_host.rstrip('/')}/trace/{trace_id}",
            "data": langfuse_data,
            "error": langfuse_error,
        },
    }


@router.post("/routing/simulate")
def simulate_routing(
    body: RouteSimulateRequest,
    dao: DaoDep,
    principal: ManagementPrincipalDep,
) -> dict[str, Any]:
    """Dry-run the Query Analyzer and show matching verified models without calling an LLM."""
    require_management_permission(principal, "audit.read")
    eff_tenant = _resolve_tenant_scope(principal, body.tenant_id)
    intent = classify_query_intent([{"role": "user", "content": body.prompt}])

    connections = {
        c.id: c
        for c in dao.list_connections(tenant_id=eff_tenant)
        if c.connection_status == "connected"
    }
    models = dao.list_models(tenant_id=eff_tenant)
    candidates: list[dict[str, Any]] = []
    for m in models:
        if not m.is_enabled or m.connection_id not in connections:
            continue
        conn = connections[m.connection_id]
        candidates.append(
            {
                "model_id": m.model_id,
                "provider_code": conn.provider_code,
                "connection_name": conn.connection_name,
                "tier": infer_model_tier(m.model_id),
                "verified": m.access_status == "VERIFIED",
                "matches_tier": infer_model_tier(m.model_id) == intent.tier,
            }
        )
    candidates.sort(key=lambda c: (c["verified"], c["matches_tier"]), reverse=True)
    return {
        "intent": {
            "task": intent.task,
            "domain": intent.domain,
            "role": intent.role,
            "role_confidence": round(intent.role_confidence, 3),
            "tier": intent.tier,
            "capabilities": list(intent.capabilities),
            "suggested_max_tokens": intent.suggested_max_tokens,
        },
        "candidates": candidates[:12],
    }


@router.get("/billing/reconciliation")
def get_billing_overview(
    dao: DaoDep,
    principal: ManagementPrincipalDep,
    tenant_id: str | None = Query(default=None),
) -> dict[str, Any]:
    """Return active/uncertain reservations and ledger totals for billing reconciliation."""
    require_management_permission(principal, "audit.read")
    eff_tenant = _resolve_tenant_scope(principal, tenant_id)
    reservations = dao.list_reservation_summaries(tenant_id=eff_tenant, limit=250)

    state_summary: dict[str, dict[str, Any]] = {}
    for r in reservations:
        st = str(r.get("status") or "UNKNOWN")
        entry = state_summary.setdefault(st, {"status": st, "count": 0, "reserved_usd": 0.0})
        entry["count"] += 1
        entry["reserved_usd"] = round(
            entry["reserved_usd"] + (int(r.get("reserved_micro_usd") or 0) / 1_000_000.0), 6
        )

    formatted = [
        {
            **r,
            "reserved_usd": round(int(r.get("reserved_micro_usd") or 0) / 1_000_000.0, 6),
        }
        for r in reservations
    ]
    return {
        "summary": list(state_summary.values()),
        "reservations": formatted,
    }
