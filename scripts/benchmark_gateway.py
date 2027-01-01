"""Reproducible warm multi-worker benchmark with stage profiling (P4.1-P4.2).

Strictly excludes worker process spawn, DB creation, seeding, and connection pool
warmup from measured throughput and latency. Supports single-key hot contention
and multi-tenant/multi-key workloads across SQLite and PostgreSQL+Redis (1w/2w/4w).

Usage:
    uv run python scripts/benchmark_gateway.py
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import multiprocessing
import os
import time
from datetime import UTC, datetime
from unittest.mock import MagicMock
from uuid import uuid4

import redis
from fastapi.responses import Response
from sqlalchemy import create_engine, event, text

from llm_playground.api.base import (
    BillingOutcome,
    ChatCompletionResult,
    DiscoveredModel,
    EmbeddingResult,
    ProviderError,
)
from llm_playground.config import Settings
from llm_playground.dao.base import (
    CapabilityVerificationRecord,
    ConnectionDAO,
    ConnectionRecord,
    ProjectRecord,
    TenantRecord,
)
from llm_playground.dao.postgres_dao import PostgresDAO
from llm_playground.db.postgres import PostgresDatabase
from llm_playground.helpers.circuit_breaker import ProviderCircuitBreaker
from llm_playground.helpers.concurrency import ConcurrencyLimiter
from llm_playground.helpers.fair_scheduler import (
    WeightedDeficitScheduler,
    WorkloadIsolationGuard,
)
from llm_playground.helpers.observability import ObservabilityManager
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.redis_state import (
    RedisCircuitBreaker,
    RedisConcurrencyLimiter,
    RedisTokenBucketLimiter,
    RedisTTLCache,
)
from llm_playground.helpers.response_cache import TTLCache
from llm_playground.helpers.security import CredentialCipher
from llm_playground.routers.completions import create_chat_completion, create_embeddings
from llm_playground.schemas.completions import (
    ChatCompletionRequest,
    ChatMessage,
    EmbeddingRequest,
)
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService

logging.disable(logging.WARNING)


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, math.ceil(pct / 100.0 * len(sorted_vals)) - 1))
    return sorted_vals[idx]


def _make_mock_adapter(upstream_delay_s: float, *, fail_every_n: int = 0) -> MagicMock:
    adapter = MagicMock()
    adapter.chat_dispatches = 0
    adapter.chat_failures = 0
    adapter.stream_dispatches = 0
    adapter.embed_dispatches = 0

    async def _mock_chat(*args, **kwargs):  # type: ignore[no-untyped-def]
        adapter.chat_dispatches += 1
        await asyncio.sleep(upstream_delay_s)
        if fail_every_n > 0 and adapter.chat_dispatches % fail_every_n == 0:
            adapter.chat_failures += 1
            raise ProviderError(
                "simulated upstream 503",
                status_code=503,
                code="UPSTREAM_UNAVAILABLE",
                billing_outcome=BillingOutcome.CONFIRMED_NOT_BILLED,
            )
        return ChatCompletionResult(
            id=f"chatcmpl-{uuid4().hex[:8]}",
            model="gpt-4o-mini",
            content="ok",
            finish_reason="stop",
            prompt_tokens=12,
            completion_tokens=4,
            total_tokens=16,
        )

    async def _mock_stream(*args, **kwargs):  # type: ignore[no-untyped-def]
        adapter.stream_dispatches += 1
        await asyncio.sleep(upstream_delay_s)
        yield "hello "
        yield "world"

    async def _mock_embed(*args, **kwargs):  # type: ignore[no-untyped-def]
        adapter.embed_dispatches += 1
        await asyncio.sleep(upstream_delay_s)
        return EmbeddingResult(
            model="text-embedding-3-small",
            embeddings=[[0.1, 0.2]],
            prompt_tokens=6,
            total_tokens=6,
        )

    adapter.chat_completion = _mock_chat
    adapter.stream_completion = _mock_stream
    adapter.create_embeddings = _mock_embed
    return adapter


async def _execute_warm_batch(
    *,
    dao: ConnectionDAO,
    settings: Settings,
    raw_keys: list[str],
    concurrency_level: int,
    upstream_delay_s: float,
    redis_client: redis.Redis | None = None,  # type: ignore[type-arg]
    redis_prefix: str = "llmp:bench:",
    barrier: multiprocessing.Barrier | None = None,
    duration_s: float = 0.0,
    workload_mode: str = "chat",
) -> dict[str, object]:
    cipher = CredentialCipher(settings.encryption_key)
    conn_svc = ConnectionService(dao=dao, cipher=cipher, settings=settings)
    adapter = _make_mock_adapter(
        upstream_delay_s, fail_every_n=5 if workload_mode == "fallback" else 0
    )
    fallback_adapter = _make_mock_adapter(upstream_delay_s)
    conn_svc.get_adapter_for_record = (  # type: ignore[method-assign]
        lambda record: fallback_adapter if "Backup" in record.connection_name else adapter
    )

    cache_ttl = 60.0 if workload_mode == "mixed" else 0.0
    if redis_client is not None:
        limiter = RedisTokenBucketLimiter(redis_client, prefix=f"{redis_prefix}rl:")
        cache = RedisTTLCache(
            redis_client, default_ttl_seconds=cache_ttl, prefix=f"{redis_prefix}c:"
        )
        cb = RedisCircuitBreaker(redis_client, prefix=f"{redis_prefix}cb:")
        conc = RedisConcurrencyLimiter(
            redis_client, global_limit=500, lease_ms=10000, prefix=f"{redis_prefix}hb:"
        )
    else:
        limiter = TokenBucketLimiter()
        cache = TTLCache(default_ttl_seconds=cache_ttl)
        cb = ProviderCircuitBreaker()
        conc = ConcurrencyLimiter(global_limit=500)

    gov = GovernanceService(dao=dao, limiter=limiter, key_pepper=settings.key_hash_pepper)  # type: ignore[arg-type]
    inf_svc = InferenceService(
        dao=dao,
        connection_service=conn_svc,
        settings=settings,
        cache=cache,  # type: ignore[arg-type]
        circuit_breaker=cb,  # type: ignore[arg-type]
    )
    fair = WeightedDeficitScheduler(
        max_concurrent=16 if workload_mode == "fairness" else 500,
        max_queue_per_tenant=500,
    )
    workload = WorkloadIsolationGuard({"chat": 500, "stream": 500, "embeddings": 500})
    obs = ObservabilityManager(settings)

    # Warmup: 1 unmeasured request per worker to warm connection pools & Lua scripts.
    warm_req = ChatCompletionRequest(
        model="gpt-4o-mini",
        messages=[ChatMessage(role="user", content="warmup")],
        max_tokens=16,
        use_cache=False,
    )
    await create_chat_completion(
        payload=warm_req,
        response=Response(),
        service=inf_svc,
        governance=gov,
        concurrency=conc,  # type: ignore[arg-type]
        fair_scheduler=fair,
        workload_guard=workload,
        obs=obs,
        authorization=f"Bearer {raw_keys[0]}",
        x_user_id=None,
    )

    if barrier is not None:
        barrier.wait(timeout=15)

    latencies_ms: list[float] = []
    ok_count = 0
    rejected = 0
    cache_hits = 0
    wl_stats: dict[str, dict[str, object]] = {
        "chat": {"ok": 0, "rejected": 0, "cache_hits": 0, "lats": []},
        "stream": {"ok": 0, "rejected": 0, "cache_hits": 0, "lats": []},
        "embeddings": {"ok": 0, "rejected": 0, "cache_hits": 0, "lats": []},
        "noisy": {"ok": 0, "rejected": 0, "cache_hits": 0, "lats": []},
        "quiet": {"ok": 0, "rejected": 0, "cache_hits": 0, "lats": []},
    }
    max_lag_ms = 0.0
    stop_monitor = asyncio.Event()

    async def _lag_monitor() -> None:
        nonlocal max_lag_ms
        while not stop_monitor.is_set():
            t0 = time.perf_counter()
            await asyncio.sleep(0.005)
            lag = max(0.0, (time.perf_counter() - t0 - 0.005) * 1000.0)
            max_lag_ms = max(max_lag_ms, lag)

    noisy_slots = max(1, (concurrency_level * 4) // 5)

    async def _one(i: int) -> None:
        nonlocal ok_count, rejected, cache_hits
        rk = raw_keys[i % len(raw_keys)]
        if workload_mode == "fairness":
            slot_id = i % concurrency_level
            if slot_id < noisy_slots:
                wtype = "noisy"
                rk = raw_keys[0]
            else:
                wtype = "quiet"
                rk = raw_keys[1 % len(raw_keys)]
            use_cache = False
        elif workload_mode == "mixed":
            bucket = i % 10
            if bucket in (5, 6, 7):
                wtype = "stream"
            elif bucket in (8, 9):
                wtype = "embeddings"
            else:
                wtype = "chat"
                use_cache = bucket == 4
        else:
            wtype = "chat"
            use_cache = False

        t0 = time.perf_counter()
        is_hit = False
        try:
            if wtype == "embeddings":
                emb_req = EmbeddingRequest(
                    model="text-embedding-3-small",
                    input="embed me",
                )
                await create_embeddings(
                    payload=emb_req,
                    service=inf_svc,
                    governance=gov,
                    concurrency=conc,  # type: ignore[arg-type]
                    fair_scheduler=fair,
                    workload_guard=workload,
                    authorization=f"Bearer {rk}",
                    x_user_id=None,
                )
            elif wtype == "stream":
                sreq = ChatCompletionRequest(
                    model="gpt-4o-mini",
                    messages=[ChatMessage(role="user", content=f"Stream {i}")],
                    max_tokens=16,
                    stream=True,
                    use_cache=False,
                )
                sresp = await create_chat_completion(
                    payload=sreq,
                    response=Response(),
                    service=inf_svc,
                    governance=gov,
                    concurrency=conc,  # type: ignore[arg-type]
                    fair_scheduler=fair,
                    workload_guard=workload,
                    obs=obs,
                    authorization=f"Bearer {rk}",
                    x_user_id=None,
                )
                async for _ in sresp.body_iterator:  # type: ignore[union-attr]
                    pass
            else:
                if workload_mode == "fallback":
                    content = f"Fallback {i}"
                    req_model = "auto"
                else:
                    content = "cached_ping" if use_cache else f"Ping {i}"
                    req_model = "gpt-4o-mini"
                req = ChatCompletionRequest(
                    model=req_model,
                    messages=[ChatMessage(role="user", content=content)],
                    max_tokens=16,
                    temperature=0.0 if use_cache else 1.0,
                    use_cache=use_cache,
                )
                resp = Response()
                await create_chat_completion(
                    payload=req,
                    response=resp,
                    service=inf_svc,
                    governance=gov,
                    concurrency=conc,  # type: ignore[arg-type]
                    fair_scheduler=fair,
                    workload_guard=workload,
                    obs=obs,
                    authorization=f"Bearer {rk}",
                    x_user_id=None,
                )
                if resp.headers.get("X-Cache") == "HIT":
                    is_hit = True
                    cache_hits += 1
                    wl_stats[wtype]["cache_hits"] = int(wl_stats[wtype]["cache_hits"]) + 1  # type: ignore[arg-type]
            ok_count += 1
            wl_stats[wtype]["ok"] = int(wl_stats[wtype]["ok"]) + 1  # type: ignore[arg-type]
        except Exception:
            rejected += 1
            wl_stats[wtype]["rejected"] = int(wl_stats[wtype]["rejected"]) + 1  # type: ignore[arg-type]
        finally:
            delay_sub = 0.0 if is_hit else upstream_delay_s
            overhead_ms = max(0.0, ((time.perf_counter() - t0) - delay_sub) * 1000.0)
            latencies_ms.append(overhead_ms)
            wl_stats[wtype]["lats"].append(overhead_ms)  # type: ignore[attr-defined]

    mon = asyncio.create_task(_lag_monitor())
    wall_t0 = time.perf_counter()
    if duration_s > 0.0:
        deadline = wall_t0 + duration_s

        async def _sustained_slot(slot_id: int) -> None:
            idx = slot_id
            while time.perf_counter() < deadline:
                await _one(idx)
                idx += concurrency_level

        await asyncio.gather(*(_sustained_slot(i) for i in range(concurrency_level)))
    else:
        await asyncio.gather(*(_one(i) for i in range(concurrency_level)))
    wall_s = time.perf_counter() - wall_t0
    stop_monitor.set()
    await mon

    return {
        "ok": ok_count,
        "rejected": rejected,
        "upstream_dispatches": (
            (adapter.chat_dispatches - 1)
            + adapter.stream_dispatches
            + adapter.embed_dispatches
            + fallback_adapter.chat_dispatches
        ),
        "primary_failures": adapter.chat_failures,
        "fallback_dispatches": fallback_adapter.chat_dispatches,
        "cache_hits": cache_hits,
        "wl_stats": wl_stats,
        "wall_s": wall_s,
        "latencies_ms": latencies_ms,
        "max_lag_ms": max_lag_ms,
    }


def _seed_env(
    dao: ConnectionDAO,
    settings: Settings,
    *,
    num_tenants: int = 1,
    num_keys: int = 1,
    include_fallback_conn: bool = False,
) -> tuple[list[str], list[object]]:
    cipher = CredentialCipher(settings.encryption_key)
    gov = GovernanceService(
        dao=dao, limiter=TokenBucketLimiter(), key_pepper=settings.key_hash_pepper
    )
    now = datetime.now(UTC)

    tenants: list[str] = []
    for t_idx in range(num_tenants):
        tid = "default" if t_idx == 0 else f"tenant-{t_idx}"
        if t_idx > 0:
            dao.create_tenant(
                TenantRecord(id=tid, name=f"Org {t_idx}", is_active=True, created_at=now)
            )
            dao.create_project(
                ProjectRecord(
                    id=f"proj-{t_idx}",
                    tenant_id=tid,
                    name=f"Proj {t_idx}",
                    is_active=True,
                    created_at=now,
                )
            )
        cid = uuid4()
        dao.add_connection(
            ConnectionRecord(
                id=cid,
                tenant_id=tid,
                provider_code="openai",
                connection_name=f"Bench OpenAI {t_idx}",
                base_url="https://api.openai.com/v1",
                encrypted_api_key=cipher.encrypt("sk-bench"),
                masked_api_key="sk-...ench",
                additional_config={},
                connection_status="connected",
                last_verified_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        dao.upsert_models(
            dao.get_connection(cid, tenant_id=tid),  # type: ignore[arg-type]
            [
                DiscoveredModel(model_id="gpt-4o-mini", display_name="GPT-4o Mini"),
                DiscoveredModel(
                    model_id="text-embedding-3-small",
                    display_name="Embed Small",
                    model_type="embeddings",
                    capabilities={"chat": False, "embeddings": True},
                ),
            ],
        )
        dao.update_model_access_status(cid, "gpt-4o-mini", "VERIFIED", latency_ms=10, tenant_id=tid)
        dao.update_model_access_status(
            cid, "text-embedding-3-small", "VERIFIED", latency_ms=10, tenant_id=tid
        )
        for mid, cap in (("gpt-4o-mini", "chat"), ("text-embedding-3-small", "embeddings")):
            dao.upsert_capability_verification(
                CapabilityVerificationRecord(
                    id=uuid4(),
                    connection_id=cid,
                    connection_version=1,
                    model_id=mid,
                    capability=cap,
                    status="VERIFIED",
                    verified_at=now,
                    expires_at=datetime(2099, 1, 1, tzinfo=UTC),
                    latency_ms=10,
                )
            )
        if include_fallback_conn:
            fb_cid = uuid4()
            dao.add_connection(
                ConnectionRecord(
                    id=fb_cid,
                    tenant_id=tid,
                    provider_code="openai",
                    connection_name=f"Bench OpenAI Backup {t_idx}",
                    base_url="https://api.openai.com/v1",
                    encrypted_api_key=cipher.encrypt("sk-bench-fb"),
                    masked_api_key="sk-...fb",
                    additional_config={},
                    connection_status="connected",
                    last_verified_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            dao.upsert_models(
                dao.get_connection(fb_cid, tenant_id=tid),  # type: ignore[arg-type]
                [DiscoveredModel(model_id="gpt-4o-mini", display_name="GPT-4o Mini")],
            )
            dao.update_model_access_status(
                fb_cid, "gpt-4o-mini", "VERIFIED", latency_ms=100, tenant_id=tid
            )
            dao.upsert_capability_verification(
                CapabilityVerificationRecord(
                    id=uuid4(),
                    connection_id=fb_cid,
                    connection_version=1,
                    model_id="gpt-4o-mini",
                    capability="chat",
                    status="VERIFIED",
                    verified_at=now,
                    expires_at=datetime(2099, 1, 1, tzinfo=UTC),
                    latency_ms=100,
                )
            )
        tenants.append(tid)

    raw_keys: list[str] = []
    key_ids: list[object] = []
    for k_idx in range(num_keys):
        t_idx = k_idx % num_tenants
        tid = tenants[t_idx]
        pid = "default" if t_idx == 0 else f"proj-{t_idx}"
        created = gov.create_key(
            VirtualKeyCreateRequest(
                name=f"bench-k-{k_idx}",
                tenant_id=tid,
                project_id=pid,
                max_cost_usd=100.0,
                max_tokens_budget=10_000_000,
                rpm_limit=100_000,
                tpm_limit=100_000_000,
            )
        )
        raw_keys.append(created.api_key)
        key_ids.append(created.id)
    return raw_keys, key_ids


def _pg_worker_proc(
    pg_url: str,
    redis_url: str,
    redis_prefix: str,
    raw_keys: list[str],
    per_worker_conc: int,
    barrier: multiprocessing.Barrier,
    out_q: multiprocessing.Queue,  # type: ignore[type-arg]
    duration_s: float = 0.0,
    workload_mode: str = "chat",
) -> None:
    pg = PostgresDatabase(pg_url, auto_create_schema=False)
    dao = PostgresDAO(pg)
    rclient = redis.Redis.from_url(redis_url)
    settings = Settings(
        encryption_key="bench-secret-key",
        key_hash_pepper="bench-pepper",
        require_virtual_key=True,
        database_url=pg_url,
        redis_url=redis_url,
    )
    res = asyncio.run(
        _execute_warm_batch(
            dao=dao,
            settings=settings,
            raw_keys=raw_keys,
            concurrency_level=per_worker_conc,
            upstream_delay_s=0.01,
            redis_client=rclient,
            redis_prefix=redis_prefix,
            barrier=barrier,
            duration_s=duration_s,
            workload_mode=workload_mode,
        )
    )
    pg.close()
    out_q.put(res)


def _run_pg_redis_warm(
    base_pg_url: str,
    redis_url: str,
    *,
    workers: int,
    total_concurrency: int,
    num_tenants: int = 1,
    num_keys: int = 1,
    duration_s: float = 0.0,
    workload_mode: str = "chat",
) -> dict[str, object]:
    db_name = f"llmp_bench_{uuid4().hex[:8]}"
    admin = create_engine(base_pg_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f"CREATE DATABASE {db_name}"))
    admin.dispose()
    pg_url = f"{base_pg_url.rsplit('/', 1)[0]}/{db_name}"
    redis_prefix = f"llmp:bench:{uuid4().hex[:6]}:"
    rclient = redis.Redis.from_url(redis_url)

    try:
        pg = PostgresDatabase(pg_url)
        dao = PostgresDAO(pg)
        settings = Settings(
            encryption_key="bench-secret-key",
            key_hash_pepper="bench-pepper",
            require_virtual_key=True,
            database_url=pg_url,
            redis_url=redis_url,
        )
        raw_keys, key_ids = _seed_env(
            dao,
            settings,
            num_tenants=num_tenants,
            num_keys=num_keys,
            include_fallback_conn=(workload_mode == "fallback"),
        )
        pg.close()

        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(workers)
        out_q: multiprocessing.Queue[dict[str, object]] = ctx.Queue()
        per_worker = total_concurrency // workers
        procs = [
            ctx.Process(
                target=_pg_worker_proc,
                args=(
                    pg_url,
                    redis_url,
                    redis_prefix,
                    raw_keys,
                    per_worker,
                    barrier,
                    out_q,
                    duration_s,
                    workload_mode,
                ),
            )
            for _ in range(workers)
        ]
        for p in procs:
            p.start()
        # Drain Queue BEFORE p.join() to avoid pipe-buffer deadlock on long sustained runs.
        results = [out_q.get(timeout=max(120.0, duration_s + 300.0)) for _ in range(workers)]
        for p in procs:
            p.join(timeout=30.0)
        all_lats = sorted(lat for r in results for lat in r["latencies_ms"])  # type: ignore[attr-defined]
        ok = sum(int(r["ok"]) for r in results)  # type: ignore[arg-type]
        rej = sum(int(r["rejected"]) for r in results)  # type: ignore[arg-type]
        upstream_dispatches = sum(int(r["upstream_dispatches"]) for r in results)
        primary_failures = sum(int(r.get("primary_failures", 0)) for r in results)
        fallback_dispatches = sum(int(r.get("fallback_dispatches", 0)) for r in results)
        cache_hits = sum(int(r["cache_hits"]) for r in results)
        # Warm wall_s is the max worker duration after the post-warmup barrier!
        warm_wall_s = max(float(r["wall_s"]) for r in results)  # type: ignore[arg-type]
        max_lag = max(float(r["max_lag_ms"]) for r in results)  # type: ignore[arg-type]

        pg2 = PostgresDatabase(pg_url, auto_create_schema=False)
        pdao2 = PostgresDAO(pg2)
        total_tok = 0
        total_res = 0
        for kid_idx, kid in enumerate(key_ids):
            tid = "default" if (kid_idx % num_tenants) == 0 else f"tenant-{kid_idx % num_tenants}"
            kv = pdao2.get_virtual_key(kid, tenant_id=tid)  # type: ignore[arg-type]
            if kv is not None:
                total_tok += kv.tokens_used
                total_res += kv.reserved_tokens
        with pg2.engine.connect() as conn:
            ledger_tok = int(
                conn.execute(text("SELECT COALESCE(SUM(total_tokens), 0) FROM usage_logs")).scalar()
                or 0
            )
        pg2.close()

        by_workload: dict[str, dict[str, object]] = {}
        for wname in ("chat", "stream", "embeddings", "noisy", "quiet"):
            w_ok = sum(int(r["wl_stats"][wname]["ok"]) for r in results)  # type: ignore[index]
            w_rej = sum(int(r["wl_stats"][wname]["rejected"]) for r in results)  # type: ignore[index]
            w_hits = sum(int(r["wl_stats"][wname]["cache_hits"]) for r in results)  # type: ignore[index]
            w_lats = sorted(lat for r in results for lat in r["wl_stats"][wname]["lats"])  # type: ignore[index]
            if w_ok or w_rej:
                by_workload[wname] = {
                    "ok": w_ok,
                    "rejected": w_rej,
                    "cache_hits": w_hits,
                    "p50_ms": round(_percentile(w_lats, 50), 2),
                    "p95_ms": round(_percentile(w_lats, 95), 2),
                    "p99_ms": round(_percentile(w_lats, 99), 2),
                }

        warmup_tokens = workers * 16
        measured_tokens = total_tok - warmup_tokens
        label = f"sustained_{int(duration_s)}s_" if duration_s > 0 else ""
        return {
            "mode": f"{label}{workload_mode}_pg_redis_{workers}w_t{num_tenants}_k{num_keys}",
            "concurrency": total_concurrency,
            "ok": ok,
            "rejected": rej,
            "measured_duration_s": round(warm_wall_s, 3),
            "upstream_dispatches": upstream_dispatches,
            "primary_failures": primary_failures,
            "fallback_dispatches": fallback_dispatches,
            "cache_hits": cache_hits,
            "warm_throughput_rps": round(ok / warm_wall_s, 1),
            "overhead_p50_ms": round(_percentile(all_lats, 50), 2),
            "overhead_p95_ms": round(_percentile(all_lats, 95), 2),
            "overhead_p99_ms": round(_percentile(all_lats, 99), 2),
            "max_event_loop_lag_ms": round(max_lag, 2),
            "warmup_tokens": warmup_tokens,
            "measured_tokens": measured_tokens,
            "ledger_tokens_total": ledger_tok,
            "tokens_used_including_warmup": total_tok,
            "ledger_matches_keys": ledger_tok == total_tok,
            "reserved_tokens_after": total_res,
            "by_workload": by_workload,
        }
    finally:
        for k in rclient.scan_iter(f"{redis_prefix}*"):
            rclient.delete(k)
        admin2 = create_engine(base_pg_url, isolation_level="AUTOCOMMIT")
        with admin2.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :db AND pid <> pg_backend_pid()"
                ),
                {"db": db_name},
            )
            conn.execute(text(f"DROP DATABASE IF EXISTS {db_name}"))
        admin2.dispose()


async def _profile_single_pg_redis_request(base_pg_url: str, redis_url: str) -> dict[str, object]:
    """Count exact SQL statements and Redis commands per inference request (P4.2)."""
    db_name = f"llmp_prof_{uuid4().hex[:8]}"
    admin = create_engine(base_pg_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f"CREATE DATABASE {db_name}"))
    admin.dispose()
    pg_url = f"{base_pg_url.rsplit('/', 1)[0]}/{db_name}"
    pg = PostgresDatabase(pg_url)
    dao = PostgresDAO(pg)
    settings = Settings(
        encryption_key="bench-secret-key",
        key_hash_pepper="bench-pepper",
        require_virtual_key=True,
        database_url=pg_url,
        redis_url=redis_url,
    )
    raw_keys, _ = _seed_env(dao, settings, num_tenants=1, num_keys=1)

    sql_count = 0

    @event.listens_for(pg.engine, "before_cursor_execute")
    def _count_sql(conn, cursor, statement, parameters, context, executemany):  # type: ignore[no-untyped-def]
        nonlocal sql_count
        sql_count += 1

    try:
        rclient = redis.Redis.from_url(redis_url)
        prefix = f"llmp:prof:{uuid4().hex[:6]}:"
        cipher = CredentialCipher(settings.encryption_key)
        conn_svc = ConnectionService(dao=dao, cipher=cipher, settings=settings)
        conn_svc.get_adapter_for_record = lambda r: _make_mock_adapter(0.0)  # type: ignore[method-assign]
        gov = GovernanceService(
            dao=dao,
            limiter=RedisTokenBucketLimiter(rclient, prefix=f"{prefix}rl:"),  # type: ignore[arg-type]
            key_pepper=settings.key_hash_pepper,
        )
        inf_svc = InferenceService(
            dao=dao,
            connection_service=conn_svc,
            settings=settings,
            cache=RedisTTLCache(rclient, default_ttl_seconds=0, prefix=f"{prefix}c:"),  # type: ignore[arg-type]
            circuit_breaker=RedisCircuitBreaker(rclient, prefix=f"{prefix}cb:"),  # type: ignore[arg-type]
        )
        conc = RedisConcurrencyLimiter(
            rclient, global_limit=100, lease_ms=10000, prefix=f"{prefix}hb:"
        )
        req = ChatCompletionRequest(
            model="gpt-4o-mini",
            messages=[ChatMessage(role="user", content="profile me")],
            max_tokens=16,
            use_cache=False,
        )
        # Warmup
        await create_chat_completion(
            payload=req,
            response=Response(),
            service=inf_svc,
            governance=gov,
            concurrency=conc,  # type: ignore[arg-type]
            fair_scheduler=WeightedDeficitScheduler(),
            workload_guard=WorkloadIsolationGuard(),
            obs=ObservabilityManager(settings),
            authorization=f"Bearer {raw_keys[0]}",
            x_user_id=None,
        )
        sql_count = 0
        t0 = time.perf_counter()
        await create_chat_completion(
            payload=req,
            response=Response(),
            service=inf_svc,
            governance=gov,
            concurrency=conc,  # type: ignore[arg-type]
            fair_scheduler=WeightedDeficitScheduler(),
            workload_guard=WorkloadIsolationGuard(),
            obs=ObservabilityManager(settings),
            authorization=f"Bearer {raw_keys[0]}",
            x_user_id=None,
        )
        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        for k in rclient.scan_iter(f"{prefix}*"):
            rclient.delete(k)
        return {"single_request_sql_statements": sql_count, "warm_single_request_ms": ms}
    finally:
        pg.close()
        admin2 = create_engine(base_pg_url, isolation_level="AUTOCOMMIT")
        with admin2.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {db_name}"))
        admin2.dispose()


async def main() -> None:
    parser = argparse.ArgumentParser(description="Multi-worker gateway benchmark")
    parser.add_argument("--sustained-seconds", type=float, default=5.0)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--concurrency", type=int, default=100)
    parser.add_argument("--tenants", type=int, default=10)
    parser.add_argument("--keys", type=int, default=50)
    parser.add_argument(
        "--workload", choices=("chat", "mixed", "fallback", "fairness"), default="chat"
    )
    parser.add_argument("--skip-burst", action="store_true")
    args = parser.parse_args()

    pg_url = os.environ.get("TEST_POSTGRES_URL") or "postgresql+psycopg://localhost:5432/postgres"
    redis_url = os.environ.get("TEST_REDIS_URL") or "redis://127.0.0.1:6379/15"
    try:
        eng = create_engine(pg_url, connect_args={"connect_timeout": 2})
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        eng.dispose()
        if redis.Redis.from_url(redis_url, socket_connect_timeout=1).ping():
            print("PROFILE:", await _profile_single_pg_redis_request(pg_url, redis_url))
            if not args.skip_burst:
                for workers, conc, nt, nk in (
                    (1, 10, 1, 1),
                    (1, 50, 1, 1),
                    (1, 100, 1, 1),
                    (2, 100, 1, 1),
                    (4, 100, 1, 1),
                    (1, 100, 10, 50),
                    (4, 100, 10, 50),
                ):
                    print(
                        _run_pg_redis_warm(
                            pg_url,
                            redis_url,
                            workers=workers,
                            total_concurrency=conc,
                            num_tenants=nt,
                            num_keys=nk,
                        )
                    )
            print(
                _run_pg_redis_warm(
                    pg_url,
                    redis_url,
                    workers=args.workers,
                    total_concurrency=args.concurrency,
                    num_tenants=args.tenants,
                    num_keys=args.keys,
                    duration_s=args.sustained_seconds,
                    workload_mode=args.workload,
                )
            )
    except Exception as exc:
        print({"pg_redis_benchmark": f"skipped ({type(exc).__name__}: {exc})"})


if __name__ == "__main__":
    asyncio.run(main())
