"""Reproducible 60-query live routing evaluation runner for llm-smart-router.

Sends queries through the real FastAPI `/v1/chat/completions` endpoint with `model="auto"`
and records classifier output, model routing, token accounting, latency, and errors without
modifying or bypassing the router. Never prints or persists API keys or auth headers.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import statistics
import tempfile
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from dotenv import dotenv_values

from llm_playground.api.base import DiscoveredModel
from llm_playground.api.clients.openai_compatible import OpenAICompatibleAdapter
from llm_playground.api.registry import get_provider
from llm_playground.config import Settings
from llm_playground.dao.base import (
    CapabilityVerificationRecord,
    ConnectionRecord,
    ProjectRecord,
    TenantRecord,
)
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.concurrency import ConcurrencyLimiter
from llm_playground.helpers.query_router import classify_query_intent
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.response_cache import TTLCache
from llm_playground.helpers.security import CredentialCipher
from llm_playground.main import app
from llm_playground.routers.deps import (
    get_concurrency_limiter,
    get_dao,
    get_governance_service,
    get_inference_service,
    get_response_cache,
)
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService

_SECRET_RE = re.compile(r"(?:sk-|llmp_|Bearer\s+)[A-Za-z0-9._-]+")


def _redact(text: str | None) -> str:
    if not text:
        return ""
    return _SECRET_RE.sub("[REDACTED]", text)


def _load_credentials() -> tuple[str, str]:
    merged: dict[str, str] = {}
    for candidate in (Path("../.env"), Path(".env")):
        if candidate.exists():
            for k, v in dotenv_values(candidate).items():
                if v:
                    merged[k] = v
    api_key = (
        os.getenv("OPENAI_API_KEY")
        or os.getenv("KODEKLOUD_OPENAI_API_KEY")
        or merged.get("kodekloud_openai_api_key")
        or merged.get("OPENAI_API_KEY")
        or ""
    )
    base_url = os.getenv("OPENAI_BASE_URL") or merged.get("base_url") or ""
    if not api_key or not base_url:
        raise RuntimeError(
            "Missing API key or base_url in environment / .env (checked OPENAI_API_KEY, "
            "kodekloud_openai_api_key, OPENAI_BASE_URL, base_url)."
        )
    return api_key, base_url


def load_queries(
    jsonl_path: Path,
    *,
    limit: int | None = None,
    query_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with jsonl_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            if query_ids and item["query_id"] not in query_ids:
                continue
            rows.append(item)
            if limit is not None and len(rows) >= limit:
                break
    return rows


async def _discover_verified_models(
    *,
    api_key: str,
    base_url: str,
    candidate_ids: list[str] | None = None,
) -> list[DiscoveredModel]:
    spec = get_provider("openai")
    adapter = OpenAICompatibleAdapter(
        spec=spec,
        api_key=api_key,
        base_url=base_url,
        timeout=15.0,
        allow_private=True,
    )
    discovered = await adapter.list_models()
    by_id = {m.model_id: m for m in discovered if m.model_type == "chat"}
    targets = candidate_ids or ["claude-haiku-5-5", "gpt-6-luna"]
    verified: list[DiscoveredModel] = []
    for mid in targets:
        if mid not in by_id:
            continue
        try:
            res = await adapter.chat_completion(
                model=mid,
                messages=[{"role": "user", "content": "Reply with OK"}],
                temperature=0.0,
                max_tokens=5,
            )
            if res.content:
                verified.append(by_id[mid])
        except Exception:
            continue
    return verified


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


_FINE_TO_CANONICAL_TASK = {
    "trivial_chitchat": "trivial_chitchat",
    "general_knowledge": "text_summary_qa",
    "creative_generation": "text_summary_qa",
    "text_summary_qa": "text_summary_qa",
    "text_transformation": "text_summary_qa",
    "translation": "text_summary_qa",
    "classification": "structured_json_extract",
    "structured_json_extract": "structured_json_extract",
    "code_generation": "coding_debug",
    "code_debugging": "coding_debug",
    "coding_debug": "coding_debug",
    "math_calculation": "deep_reasoning_math",
    "deep_reasoning_math": "deep_reasoning_math",
    "deep_reasoning": "deep_reasoning_math",
    "architecture_design": "deep_reasoning_math",
}


def _canonical_task_for(item: dict[str, Any]) -> str:
    if item.get("expected_canonical_task"):
        return str(item["expected_canonical_task"])
    return _FINE_TO_CANONICAL_TASK.get(str(item.get("expected_task", "")), "text_summary_qa")


def compute_summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(results)
    succeeded = [r for r in results if r["http_status"] == 200]
    failed = [r for r in results if r["http_status"] != 200]
    non_ambiguous = [r for r in results if not r.get("ambiguous")]

    def _acc(rows: list[dict[str, Any]], key_exp: str, key_act: str) -> float:
        if not rows:
            return 0.0
        matches = sum(1 for r in rows if r.get(key_exp) == r.get(key_act))
        return round(matches / len(rows) * 100.0, 2)

    tier_confusion: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    task_confusion: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    per_tier_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    per_task_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    error_breakdown: Counter[str] = Counter()

    for r in results:
        exp_tier = str(r.get("expected_tier", "unknown"))
        act_tier = str(r.get("actual_tier", "unknown"))
        exp_task = str(r.get("expected_task", "unknown"))
        act_task = str(r.get("actual_task", "unknown"))
        tier_confusion[exp_tier][act_tier] += 1
        task_confusion[exp_task][act_task] += 1
        per_tier_rows[exp_tier].append(r)
        per_task_rows[exp_task].append(r)
        if r["http_status"] != 200:
            error_breakdown[f"http_{r['http_status']}"] += 1

    latencies = [float(r["latency_ms"]) for r in succeeded if r.get("latency_ms") is not None]
    return {
        "total_queries": total,
        "succeeded": len(succeeded),
        "failed": len(failed),
        "non_ambiguous_count": len(non_ambiguous),
        "task_accuracy_all_pct": _acc(results, "expected_task", "actual_task"),
        "task_accuracy_non_ambiguous_pct": _acc(non_ambiguous, "expected_task", "actual_task"),
        "canonical_task_accuracy_all_pct": _acc(results, "expected_canonical_task", "actual_task"),
        "canonical_task_accuracy_non_ambiguous_pct": _acc(
            non_ambiguous, "expected_canonical_task", "actual_task"
        ),
        "tier_accuracy_all_pct": _acc(results, "expected_tier", "actual_tier"),
        "tier_accuracy_non_ambiguous_pct": _acc(non_ambiguous, "expected_tier", "actual_tier"),
        "role_accuracy_all_pct": _acc(results, "expected_role", "actual_role"),
        "role_accuracy_non_ambiguous_pct": _acc(non_ambiguous, "expected_role", "actual_role"),
        "model_accuracy_all_pct": _acc(results, "expected_model", "actual_model"),
        "model_accuracy_non_ambiguous_pct": _acc(non_ambiguous, "expected_model", "actual_model"),
        "per_tier_accuracy_pct": {
            t: _acc(rows, "expected_tier", "actual_tier")
            for t, rows in sorted(per_tier_rows.items())
        },
        "per_task_accuracy_pct": {
            t: _acc(rows, "expected_task", "actual_task")
            for t, rows in sorted(per_task_rows.items())
        },
        "tier_confusion_matrix": {k: dict(v) for k, v in sorted(tier_confusion.items())},
        "task_confusion_matrix": {k: dict(v) for k, v in sorted(task_confusion.items())},
        "latency_ms": {
            "median": round(statistics.median(latencies), 2) if latencies else 0.0,
            "p95": _percentile(latencies, 95),
            "p99": _percentile(latencies, 99),
        },
        "error_breakdown": dict(error_breakdown),
    }


def render_markdown_report(
    *,
    summary: dict[str, Any],
    results: list[dict[str, Any]],
    concurrency: int,
    generated_at: str,
) -> str:
    lines: list[str] = [
        f"# Live 60-Query Routing Evaluation Report (concurrency={concurrency})",
        "",
        f"Generated: `{generated_at}`",
        "",
        "## 1. Overall Summary",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Total Queries | {summary['total_queries']} |",
        f"| Succeeded (HTTP 200) | {summary['succeeded']} |",
        f"| Failed / Timed Out | {summary['failed']} |",
        (
            f"| Canonical Task Accuracy (All / Non-ambiguous) | "
            f"{summary['canonical_task_accuracy_all_pct']}% / "
            f"{summary['canonical_task_accuracy_non_ambiguous_pct']}% |"
        ),
        (
            f"| Fine-Grained Task Accuracy (All / Non-ambiguous) | "
            f"{summary['task_accuracy_all_pct']}% / "
            f"{summary['task_accuracy_non_ambiguous_pct']}% |"
        ),
        (
            f"| Tier Accuracy (All / Non-ambiguous) | {summary['tier_accuracy_all_pct']}% / "
            f"{summary['tier_accuracy_non_ambiguous_pct']}% |"
        ),
        (
            f"| Role Accuracy (All / Non-ambiguous) | {summary['role_accuracy_all_pct']}% / "
            f"{summary['role_accuracy_non_ambiguous_pct']}% |"
        ),
        (
            f"| Model Routing Accuracy (All / Non-ambiguous) | "
            f"{summary['model_accuracy_all_pct']}% / "
            f"{summary['model_accuracy_non_ambiguous_pct']}% |"
        ),
        f"| Latency Median (p50) | {summary['latency_ms']['median']} ms |",
        f"| Latency p95 | {summary['latency_ms']['p95']} ms |",
        f"| Latency p99 | {summary['latency_ms']['p99']} ms |",
        "",
        "## 2. Per-Tier Accuracy & Confusion Matrix",
        "",
        "| Expected Tier | Accuracy |",
        "|---|---:|",
    ]
    for tier, acc in summary["per_tier_accuracy_pct"].items():
        lines.append(f"| `{tier}` | {acc}% |")

    lines.extend(["", "### Tier Confusion Matrix (`expected -> {actual: count}`)", ""])
    for exp_t, counts in summary["tier_confusion_matrix"].items():
        lines.append(f"- `{exp_t}`: `{json.dumps(counts)}`")

    lines.extend(["", "## 3. Per-Task Accuracy", "", "| Expected Task | Accuracy |", "|---|---:|"])
    for task, acc in summary["per_task_accuracy_pct"].items():
        lines.append(f"| `{task}` | {acc}% |")

    mismatches = [
        r
        for r in results
        if not r.get("ambiguous")
        and (
            r.get("expected_tier") != r.get("actual_tier")
            or r.get("expected_model") != r.get("actual_model")
        )
    ]
    lines.extend(
        [
            "",
            f"## 4. Non-Ambiguous Tier/Model Mismatches ({len(mismatches)})",
            "",
            "| ID | Expected Tier / Model | Actual Tier / Model | Actual Task | Query |",
            "|---|---|---|---|---|",
        ]
    )
    for r in mismatches:
        q_short = str(r["query"]).replace("|", "\\|")[:70]
        lines.append(
            f"| {r['query_id']} | `{r['expected_tier']}` / `{r['expected_model']}` | "
            f"`{r['actual_tier']}` / `{r['actual_model']}` | `{r['actual_task']}` | {q_short} |"
        )

    ambiguous = [r for r in results if r.get("ambiguous")]
    lines.extend(
        [
            "",
            f"## 5. Ambiguous Stress Prompts (Manual Review, {len(ambiguous)})",
            "",
            "| ID | Expected Tier / Model | Actual Tier / Model | Actual Task | Query |",
            "|---|---|---|---|---|",
        ]
    )
    for r in ambiguous:
        q_short = str(r["query"]).replace("|", "\\|")[:70]
        lines.append(
            f"| {r['query_id']} | `{r['expected_tier']}` / `{r['expected_model']}` | "
            f"`{r['actual_tier']}` / `{r['actual_model']}` | `{r['actual_task']}` | {q_short} |"
        )

    failed_rows = [r for r in results if r["http_status"] != 200]
    lines.extend(["", f"## 6. Failed Requests & Timeouts ({len(failed_rows)})", ""])
    if not failed_rows:
        lines.append("None.")
    else:
        lines.append("| ID | Status | Error |")
        lines.append("|---|---:|---|")
        for r in failed_rows:
            lines.append(f"| {r['query_id']} | {r['http_status']} | `{r.get('error', '')}` |")

    return "\n".join(lines) + "\n"


async def run_evaluation(
    *,
    queries: list[dict[str, Any]],
    concurrency: int,
    timeout_s: float,
    out_dir: Path,
    allow_retry: bool = False,
    prefix: str = "routing_evaluation",
) -> dict[str, Any]:
    api_key, base_url = _load_credentials()
    verified_models = await _discover_verified_models(api_key=api_key, base_url=base_url)
    if not verified_models:
        raise RuntimeError("No accessible verified chat models found for the configured API key.")

    with tempfile.TemporaryDirectory() as td:
        dao = SqliteDAO(Database(str(Path(td) / "eval_live.db")))
        gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="eval-pepper")
        cipher = CredentialCipher("eval-enc")
        settings = Settings(
            require_virtual_key=True,
            management_api_key="eval-mgmt",
            encryption_key="eval-enc",
            key_hash_pepper="eval-pepper",
            allow_private_base_urls=True,
            request_timeout_seconds=timeout_s,
        )
        conn_svc = ConnectionService(dao=dao, settings=settings, cipher=cipher)
        cache = TTLCache(default_ttl_seconds=60.0)
        inf = InferenceService(dao=dao, connection_service=conn_svc, settings=settings, cache=cache)
        conc_limiter = ConcurrencyLimiter(global_limit=max(50, concurrency * 4))

        now = datetime.now(UTC)
        dao.create_tenant(
            TenantRecord(id="eval-t1", name="eval-t1", is_active=True, created_at=now)
        )
        dao.create_project(
            ProjectRecord(
                id="eval-p1", tenant_id="eval-t1", name="eval-p1", is_active=True, created_at=now
            )
        )

        cid = uuid4()
        conn = ConnectionRecord(
            id=cid,
            tenant_id="eval-t1",
            provider_code="openai",
            connection_name="Eval-Live",
            base_url=base_url,
            encrypted_api_key=cipher.encrypt(api_key),
            masked_api_key="sk-...eval",
            additional_config={},
            connection_status="connected",
            last_verified_at=now,
            created_at=now,
            updated_at=now,
        )
        dao.add_connection(conn)
        dao.upsert_models(conn, verified_models)
        for m in verified_models:
            dao.update_model_access_status(
                cid, m.model_id, "VERIFIED", latency_ms=50, tenant_id="eval-t1"
            )
            dao.upsert_capability_verification(
                CapabilityVerificationRecord(
                    id=uuid4(),
                    connection_id=cid,
                    connection_version=1,
                    model_id=m.model_id,
                    capability="chat",
                    status="VERIFIED",
                    verified_at=now,
                    expires_at=now + timedelta(hours=1),
                    latency_ms=50,
                )
            )

        vkey = gov.create_key(
            VirtualKeyCreateRequest(name="eval-key", tenant_id="eval-t1", project_id="eval-p1")
        )

        import llm_playground.helpers.auth as auth_mod
        import llm_playground.routers.completions as comp_mod

        orig_comp_settings = comp_mod.get_settings
        orig_auth_settings = auth_mod.get_settings
        comp_mod.get_settings = lambda: settings  # type: ignore[assignment]
        auth_mod.get_settings = lambda: settings  # type: ignore[assignment]
        app.dependency_overrides[get_dao] = lambda: dao
        app.dependency_overrides[get_governance_service] = lambda: gov
        app.dependency_overrides[get_inference_service] = lambda: inf
        app.dependency_overrides[get_response_cache] = lambda: cache
        app.dependency_overrides[get_concurrency_limiter] = lambda: conc_limiter

        sem = asyncio.Semaphore(max(1, concurrency))
        results: list[dict[str, Any]] = []
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
                timeout=timeout_s,
            ) as client:

                async def _eval_one(item: dict[str, Any]) -> dict[str, Any]:
                    msgs = [{"role": "user", "content": item["query"]}]
                    intent = classify_query_intent(msgs)
                    headers = {
                        "Authorization": f"Bearer {vkey.api_key}",
                        "Cache-Control": "no-store",
                        "X-Request-ID": f"eval-{item['query_id']}-{uuid4().hex[:6]}",
                    }
                    payload = {
                        "model": "auto",
                        "messages": msgs,
                        "temperature": 0.0,
                        "max_tokens": 120,
                        "routing_profile": "auto",
                    }
                    async with sem:
                        t0 = time.perf_counter()
                        attempts = 2 if allow_retry else 1
                        resp: httpx.Response | None = None
                        err_msg = ""
                        status = 0
                        for _ in range(attempts):
                            try:
                                resp = await client.post(
                                    "/v1/chat/completions", headers=headers, json=payload
                                )
                                status = resp.status_code
                                if status == 200:
                                    err_msg = ""
                                    break
                                err_msg = _redact(resp.text[:240])
                            except Exception as exc:
                                status = 504 if "Timeout" in type(exc).__name__ else 500
                                err_msg = _redact(f"{type(exc).__name__}: {exc}")
                        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

                    actual_task = intent.task
                    actual_tier = intent.tier
                    actual_role = intent.role
                    planned_model = ""
                    actual_model = ""
                    in_tok = 0
                    out_tok = 0
                    tot_tok = 0
                    route_reason = ""
                    if resp is not None and status == 200:
                        body = resp.json()
                        actual_task = resp.headers.get("X-Routed-Task", intent.task)
                        actual_role = resp.headers.get("X-Routed-Role", intent.role)
                        planned_model = resp.headers.get("X-Routed-Model", body.get("model", ""))
                        actual_model = body.get("model", "")
                        route_reason = resp.headers.get("X-Route-Reason", "")
                        usage = body.get("usage") or {}
                        in_tok = int(usage.get("prompt_tokens", 0))
                        out_tok = int(usage.get("completion_tokens", 0))
                        tot_tok = int(usage.get("total_tokens", 0))

                    return {
                        "query_id": item["query_id"],
                        "category": item.get("category", ""),
                        "ambiguous": bool(item.get("ambiguous", False)),
                        "query": item["query"],
                        "expected_task": item["expected_task"],
                        "expected_canonical_task": _canonical_task_for(item),
                        "actual_task": actual_task,
                        "expected_tier": item["expected_tier"],
                        "actual_tier": actual_tier,
                        "expected_role": item["expected_role"],
                        "actual_role": actual_role,
                        "expected_model": item["expected_model"],
                        "planned_model": planned_model,
                        "actual_model": actual_model,
                        "input_tokens": in_tok,
                        "output_tokens": out_tok,
                        "total_tokens": tot_tok,
                        "latency_ms": latency_ms,
                        "http_status": status,
                        "route_reason": route_reason,
                        "error": err_msg,
                    }

                results = list(await asyncio.gather(*(_eval_one(q) for q in queries)))
        finally:
            app.dependency_overrides.clear()
            comp_mod.get_settings = orig_comp_settings  # type: ignore[assignment]
            auth_mod.get_settings = orig_auth_settings  # type: ignore[assignment]

    results.sort(key=lambda r: r["query_id"])
    summary = compute_summary(results)
    generated_at = datetime.now(UTC).isoformat()

    def _write_outputs() -> None:
        out_dir.mkdir(parents=True, exist_ok=True)
        suffix = f"_c{concurrency}" if prefix == "routing_evaluation" else ""
        payload = {"generated_at": generated_at, "summary": summary, "results": results}
        res_name = (
            f"{prefix}_results{suffix}.json"
            if prefix == "routing_evaluation"
            else f"{prefix}_routing_results{suffix}.json"
        )
        rep_name = (
            f"{prefix}_report{suffix}.md"
            if prefix == "routing_evaluation"
            else f"{prefix}_baseline_report{suffix}.md"
        )
        (out_dir / res_name).write_text(
            json.dumps(payload, indent=2),
            encoding="utf-8",
        )
        (out_dir / rep_name).write_text(
            render_markdown_report(
                summary=summary,
                results=results,
                concurrency=concurrency,
                generated_at=generated_at,
            ),
            encoding="utf-8",
        )

    await asyncio.to_thread(_write_outputs)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="60-query live routing evaluation runner")
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path("tests/evaluation/routing_queries.jsonl"),
    )
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--query-ids", type=str, default=None, help="Comma-separated IDs")
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--out-dir", type=Path, default=Path("tests/evaluation/results"))
    parser.add_argument("--prefix", type=str, default="routing_evaluation")
    parser.add_argument("--retry", action="store_true", default=False)
    args = parser.parse_args()

    qids = {s.strip() for s in args.query_ids.split(",") if s.strip()} if args.query_ids else None
    queries = load_queries(args.dataset, limit=args.limit, query_ids=qids)
    summary = asyncio.run(
        run_evaluation(
            queries=queries,
            concurrency=args.concurrency,
            timeout_s=args.timeout,
            out_dir=args.out_dir,
            allow_retry=args.retry,
            prefix=args.prefix,
        )
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
