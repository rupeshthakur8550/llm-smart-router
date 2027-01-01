import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from uuid import UUID, uuid4

import anyio
from fastapi import APIRouter, Header, HTTPException, Response
from fastapi.responses import StreamingResponse

from llm_playground.api.base import BillingOutcome, ProviderError, UsageSource
from llm_playground.config import get_settings
from llm_playground.dao.base import ConnectionDAO, PolicyScopeRecord, VirtualKeyRecord
from llm_playground.governance import PolicyScope, resolve_effective_policy
from llm_playground.helpers.prompt_guard import (
    estimate_messages_tokens,
    estimate_tokens,
    validate_embeddings_input,
    validate_prompt_hygiene,
)
from llm_playground.helpers.query_router import (
    classify_query_intent,
    infer_model_tier,
    tier_weight,
)
from llm_playground.intelligence.query_rewriter import (
    compress_prompt_losslessly,
    rewrite_query_adaptively,
)
from llm_playground.prompts.composer import compose_messages
from llm_playground.prompts.registry import PROMPT_PROFILES
from llm_playground.routers.deps import (
    ConcurrencyDep,
    FairSchedulerDep,
    GovernanceServiceDep,
    InferenceServiceDep,
    ObservabilityDep,
    WorkloadGuardDep,
    get_hierarchical_limiter,
)
from llm_playground.schemas.completions import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    EmbeddingRequest,
    EmbeddingResponse,
)

router = APIRouter(prefix="/v1", tags=["Unified Inference"])

_STREAM_TIMEOUT_SECONDS = 120.0
_db_limiter_cache: tuple[int, anyio.CapacityLimiter] | None = None


def _get_db_limiter() -> anyio.CapacityLimiter:
    global _db_limiter_cache
    limit = max(1, get_settings().db_thread_pool_limit)
    if _db_limiter_cache is None or _db_limiter_cache[0] != limit:
        _db_limiter_cache = (limit, anyio.CapacityLimiter(limit))
    return _db_limiter_cache[1]


async def _run_db[T](fn: Callable[..., T], *args: object, **kwargs: object) -> T:
    """Run synchronous DAO/governance work off the event loop with bounded concurrency."""
    return await anyio.to_thread.run_sync(lambda: fn(*args, **kwargs), limiter=_get_db_limiter())


async def _run_db_shielded[T](fn: Callable[..., T], *args: object, **kwargs: object) -> T:
    """Run critical financial cleanup off-loop, shielded from task cancellation."""
    with anyio.CancelScope(shield=True):
        return await anyio.to_thread.run_sync(
            lambda: fn(*args, **kwargs), limiter=_get_db_limiter()
        )


def _to_policy_scope(rec: PolicyScopeRecord | None) -> PolicyScope | None:
    if rec is None:
        return None
    return PolicyScope(
        allowed_models=rec.allowed_models,
        allowed_providers=rec.allowed_providers,
        allowed_routing_profiles=rec.allowed_routing_profiles,
        max_input_tokens=rec.max_input_tokens,
        max_output_tokens=rec.max_output_tokens,
        max_cost_micro_usd=rec.max_cost_micro_usd,
        force_prompt_policy=rec.force_prompt_policy,
        allow_caching=rec.allow_caching,
    )


def _load_policy_scopes(
    dao: ConnectionDAO, tenant_id: str, project_id: str
) -> tuple[PolicyScope | None, PolicyScope | None, PolicyScope | None]:
    get_batch = getattr(dao, "get_policy_scopes_batch", None)
    if get_batch is not None:
        plat, ten, proj = get_batch(tenant_id, project_id)
        return _to_policy_scope(plat), _to_policy_scope(ten), _to_policy_scope(proj)
    get_scope = getattr(dao, "get_policy_scope", None)
    if get_scope is None:
        return None, None, None
    return (
        _to_policy_scope(get_scope("platform", "platform")),
        _to_policy_scope(get_scope("tenant", tenant_id)),
        _to_policy_scope(get_scope("project", project_id)),
    )


def _enforce_hierarchical_quotas(
    scopes: list[tuple[str, int, int]],
    *,
    request_id: str,
) -> None:
    limiter = get_hierarchical_limiter()
    if limiter is None or not scopes:
        return
    allowed, retry_ms, failed_scope = limiter.check_scopes(scopes, request_id=request_id)
    if not allowed:
        retry_s = max(1, (retry_ms + 999) // 1000)
        raise HTTPException(
            status_code=429,
            detail=f"Rate limit exceeded for scope '{failed_scope}'.",
            headers={"Retry-After": str(retry_s)},
        )


def _sse_error(code: str, message: str) -> str:
    return f"data: {json.dumps({'error': {'code': code, 'message': message}})}\n\n"


def _extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return None


def _authenticate_if_applicable(
    *,
    governance: GovernanceServiceDep,
    authorization: str | None,
) -> VirtualKeyRecord | None:
    settings = get_settings()
    token = _extract_bearer_token(authorization)
    if token is None:
        if settings.require_virtual_key:
            raise HTTPException(
                status_code=401,
                detail="Authorization Bearer virtual key is required.",
            )
        return None
    if not token.startswith("llmp_") and not settings.require_virtual_key:
        return None
    return governance.authenticate_key(token)


@router.post("/chat/completions", response_model=ChatCompletionResponse)
async def create_chat_completion(
    payload: ChatCompletionRequest,
    response: Response,
    service: InferenceServiceDep,
    governance: GovernanceServiceDep,
    concurrency: ConcurrencyDep,
    fair_scheduler: FairSchedulerDep,
    workload_guard: WorkloadGuardDep,
    obs: ObservabilityDep,
    authorization: str | None = Header(default=None),
    x_user_id: str | None = Header(default=None),
) -> ChatCompletionResponse | StreamingResponse:
    """Unified chat completions: Auth -> Hygiene -> Role/Prompt Policy -> Auto-Route -> Reserve."""
    started = time.perf_counter()
    settings = get_settings()

    # 1. Authenticate virtual key & resolve trusted user identity
    key_record = await asyncio.to_thread(
        _authenticate_if_applicable, governance=governance, authorization=authorization
    )
    if key_record is not None and not settings.trust_user_id_header:
        user_id = key_record.owner_user_id
    else:
        user_id = x_user_id or payload.user or "anonymous"

    # 2. Prompt hygiene, single-pass intent/role classification & trusted prompt policy
    raw_messages = [{"role": m.role, "content": m.content} for m in payload.messages]
    validate_prompt_hygiene(raw_messages)
    intent = classify_query_intent(raw_messages)

    if payload.prompt_profile is not None:
        if payload.prompt_profile not in PROMPT_PROFILES:
            raise HTTPException(
                status_code=422,
                detail=f"Unknown prompt_profile '{payload.prompt_profile}'.",
            )
        selected_role = payload.prompt_profile
    else:
        selected_role = intent.role

    p_scope, t_scope, pr_scope = await _run_db(
        _load_policy_scopes,
        service._store,
        key_record.tenant_id if key_record else "default",
        key_record.project_id if key_record else "default",
    )
    effective_policy_obj = resolve_effective_policy(
        key_record=key_record,
        requested_prompt_policy=payload.prompt_policy,
        requested_intelligence_policy=payload.intelligence_policy,
        requested_routing_profile=payload.routing_profile,
        platform_policy=p_scope,
        tenant_policy=t_scope,
        project_policy=pr_scope,
    )
    effective_policy = effective_policy_obj.prompt_policy
    rewrite_result = rewrite_query_adaptively(
        raw_messages,
        enabled=effective_policy_obj.rewrite_enabled,
    )
    compress_result = compress_prompt_losslessly(
        rewrite_result.messages,
        enabled=effective_policy_obj.compression_enabled,
    )
    effective_messages, effective_max_tokens, applied_profile, policy_applied = compose_messages(
        messages=compress_result.messages,
        role_id=selected_role,
        prompt_policy=effective_policy,
        requested_max_tokens=payload.max_tokens,
    )
    if (
        key_record is not None
        and key_record.max_output_tokens is not None
        and effective_max_tokens is not None
        and payload.max_tokens is None
    ):
        effective_max_tokens = min(effective_max_tokens, key_record.max_output_tokens)
    input_tokens = estimate_messages_tokens(effective_messages)

    # 3. Resolve the route ONCE; every later step (policy, cache, execution, stream) reuses it
    execution_id = f"exec_{uuid4().hex}"
    tenant_id = key_record.tenant_id if key_record else "default"
    project_id = key_record.project_id if key_record else "default"
    allowed_models = key_record.allowed_models or None if key_record else None
    allowed_providers = key_record.allowed_providers or None if key_record else None
    policy_fp = effective_policy_obj.fingerprint()
    prompt_ver = f"{applied_profile.id}:{applied_profile.version}" if applied_profile else "raw"
    decision = await asyncio.to_thread(
        service.resolve_route_decision,
        requested_model=payload.model,
        messages=raw_messages,
        allowed_models=allowed_models,
        allowed_providers=allowed_providers,
        tenant_id=tenant_id,
        project_id=project_id,
        virtual_key_id=str(key_record.id) if key_record else None,
        execution_id=execution_id,
        connection_id=payload.connection_id,
        intent=intent,
        routing_profile=payload.routing_profile,
        input_tokens=input_tokens,
        max_output_tokens=effective_max_tokens or 512,
        effective_policy_fingerprint=policy_fp,
        prompt_version=prompt_ver,
    )
    resolved_model = decision.model
    routed_task = decision.task
    routed_tier = decision.tier
    tier = routed_tier if payload.model == "auto" else infer_model_tier(resolved_model)

    # 4. Post-route allowlist, input/output bounds, budget reservation & RPM/TPM
    reservation_id: UUID | None = None
    reserved_micro_usd = 0
    reserved_tokens = 0
    if key_record is not None:
        t_res = time.perf_counter()
        reservation_id, reserved_micro_usd, reserved_tokens = await asyncio.to_thread(
            governance.authorize_resolved_request,
            record=key_record,
            resolved_model=resolved_model,
            user_id=user_id,
            input_tokens=input_tokens,
            max_output_tokens=effective_max_tokens,
            bucket_cost=tier_weight(tier),
            request_id=f"{execution_id}:att:1",
        )
        obs.record_pool_checkout(
            backend="postgres" if settings.database_url else "sqlite",
            operation="reserve_budget",
            duration_ms=(time.perf_counter() - t_res) * 1000.0,
        )
    active_res: list[object] = [reservation_id, reserved_micro_usd, reserved_tokens]

    async def _release_async() -> None:
        if key_record is not None and active_res[0] is not None:
            rid = active_res[0]
            rcost = active_res[1]
            rtok = active_res[2]
            active_res[0], active_res[1], active_res[2] = None, 0, 0
            await _run_db_shielded(
                governance.release_reservation,
                key_record.id,
                rcost,  # type: ignore[arg-type]
                reserved_tokens=rtok,  # type: ignore[arg-type]
                reservation_id=rid,  # type: ignore[arg-type]
            )

    concurrency_key = str(key_record.id) if key_record else "anonymous"
    key_conc_limit = key_record.max_concurrent_requests if key_record else None
    workload_name = "stream" if payload.stream else "chat"
    await _run_db(
        _enforce_hierarchical_quotas,
        [
            ("global", settings.global_rpm_limit, 1),
            (f"tenant:{tenant_id}", settings.tenant_rpm_limit, 1),
            (f"workload:{workload_name}", settings.global_rpm_limit, 1),
        ],
        request_id=execution_id,
    )

    if payload.stream:
        try:
            if reservation_id is not None and not await _run_db(
                governance.mark_reservation_in_flight, reservation_id
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Budget reservation expired before dispatch.",
                )
            provider_code, events = await service.open_stream(
                payload,
                target_model=resolved_model,
                tenant_id=tenant_id,
                allowed_providers=allowed_providers,
                messages=effective_messages,
                max_tokens=effective_max_tokens,
                decision=decision,
            )
        except BaseException:
            await _release_async()
            raise

        async def _guarded_stream() -> AsyncIterator[str]:
            generated_text_chars = 0
            stream_status = "success"
            billing_outcome = BillingOutcome.CONFIRMED_USAGE
            try:
                async with (
                    workload_guard.acquire("stream"),
                    fair_scheduler.admit(tenant_id),
                    concurrency.acquire(key=concurrency_key, key_limit=key_conc_limit),
                    asyncio.timeout(settings.stream_timeout_seconds),
                ):
                    event_iter = events.__aiter__()
                    while True:
                        try:
                            chunk = await asyncio.wait_for(
                                event_iter.__anext__(),
                                timeout=settings.stream_idle_timeout_seconds,
                            )
                        except StopAsyncIteration:
                            break
                        if chunk.startswith("data: {"):
                            try:
                                event = json.loads(chunk[6:])
                            except json.JSONDecodeError as exc:
                                raise ProviderError(
                                    f"Malformed SSE JSON event: {exc}",
                                    status_code=502,
                                    code="BAD_UPSTREAM_RESPONSE",
                                    billing_outcome=BillingOutcome.UNKNOWN,
                                ) from exc
                            delta = event.get("choices", [{}])[0].get("delta", {})
                            generated_text_chars += len(delta.get("content") or "")
                            generated_text_chars += len(delta.get("reasoning_content") or "")
                            for tc in delta.get("tool_calls") or ():
                                if isinstance(tc, dict):
                                    fn = tc.get("function") or {}
                                    if isinstance(fn, dict):
                                        generated_text_chars += len(fn.get("arguments") or "")
                        yield chunk
            except asyncio.CancelledError:
                stream_status = "client_disconnected"
                billing_outcome = BillingOutcome.UNKNOWN
                raise
            except TimeoutError:
                stream_status = "timeout"
                billing_outcome = BillingOutcome.UNKNOWN
                yield _sse_error("STREAM_TIMEOUT", "Upstream stream exceeded the time limit.")
            except ProviderError as exc:
                stream_status = "error"
                billing_outcome = exc.billing_outcome
                yield _sse_error(exc.code, exc.safe_detail)
            except Exception:
                stream_status = "error"
                billing_outcome = BillingOutcome.UNKNOWN
                raise
            finally:
                if key_record is not None and stream_status == "success":
                    # The adapter emits content deltas; SSE framing is never token usage.
                    est_out = max(1, generated_text_chars // 4) if generated_text_chars else 0
                    await _run_db_shielded(
                        governance.settle_usage,
                        record=key_record,
                        user_id=user_id,
                        model=resolved_model,
                        provider_code=provider_code,
                        prompt_tokens=input_tokens,
                        completion_tokens=est_out,
                        total_tokens=input_tokens + est_out,
                        reserved_micro_usd=reserved_micro_usd,
                        reserved_tokens=reserved_tokens,
                        reservation_id=reservation_id,
                        status=stream_status,
                    )
                elif key_record is not None and billing_outcome in (
                    BillingOutcome.NOT_DISPATCHED,
                    BillingOutcome.CONFIRMED_NOT_BILLED,
                ):
                    await _release_async()
                elif key_record is not None:
                    await _run_db_shielded(governance.mark_reservation_uncertain, reservation_id)

        return StreamingResponse(
            _guarded_stream(),
            media_type="text/event-stream",
            headers={"X-Usage-Source": UsageSource.TOKENIZER_ESTIMATED.value},
        )

    # 5. Cache lookup BEFORE acquiring bulkhead concurrency or circuit breaker
    extra_cache_params: dict[str, object] = {
        "prompt_policy": effective_policy,
        "profile_id": applied_profile.id if applied_profile else "",
        "profile_version": applied_profile.version if applied_profile else "",
    }
    try:
        cached, cache_key = await asyncio.to_thread(
            service.lookup_cached_completion,
            payload,
            target_model=resolved_model,
            tenant_id=tenant_id,
            project_id=project_id,
            messages=effective_messages,
            max_tokens=effective_max_tokens,
            extra_cache_params=extra_cache_params,
            decision=decision,
            allow_caching=effective_policy_obj.allow_caching,
            authorization_scope=str(key_record.id) if key_record else "anonymous",
        )
        if cached is not None:
            await _release_async()
            response.headers["X-Routed-Task"] = routed_task
            response.headers["X-Routed-Role"] = selected_role
            response.headers["X-Prompt-Policy-Applied"] = str(policy_applied).lower()
            response.headers["X-Query-Rewritten"] = str(rewrite_result.rewritten).lower()
            response.headers["X-Intelligence-Policy"] = effective_policy_obj.intelligence_policy
            response.headers["X-Prompt-Compressed"] = str(compress_result.applied).lower()
            response.headers["X-Tokens-Saved-Est"] = str(
                max(0, rewrite_result.original_tokens - rewrite_result.rewritten_tokens)
                + compress_result.tokens_saved
            )
            response.headers["X-Route-Reason"] = (
                decision.explanation.selection_reason
                if decision.explanation
                else f"profile={payload.routing_profile}"
            )
            response.headers["X-Routed-Model"] = cached.model
            response.headers["X-Cache"] = "HIT"
            obs.record_llm_generation(
                tenant_id=tenant_id,
                project_id=project_id,
                user_id=user_id,
                model=cached.model,
                routed_task=routed_task,
                routed_role=selected_role,
                cache_hit=True,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )
            return cached

        def _on_dispatch(attempt) -> None:  # type: ignore[no-untyped-def]
            upstream_scopes: list[tuple[str, int, int]] = [
                (f"model:{attempt.model}", settings.model_rpm_limit, 1),
            ]
            if attempt.connection_id is not None:
                upstream_scopes.append(
                    (f"conn:{attempt.connection_id}", settings.connection_rpm_limit, 1)
                )
            _enforce_hierarchical_quotas(
                upstream_scopes,
                request_id=f"{execution_id}:att:{attempt_counter[0]}",
            )
            if active_res[0] is not None and not governance.mark_reservation_in_flight(
                active_res[0]  # type: ignore[arg-type]
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Budget reservation expired before dispatch.",
                )
            attempt_dispatched[0] = True

        def _on_attempt_failed(_attempt, exc: ProviderError) -> None:  # type: ignore[no-untyped-def]
            if key_record is None:
                return
            if exc.billing_outcome in (
                BillingOutcome.NOT_DISPATCHED,
                BillingOutcome.CONFIRMED_NOT_BILLED,
            ):
                governance.release_reservation(
                    key_record.id,
                    active_res[1],  # type: ignore[arg-type]
                    reserved_tokens=active_res[2],  # type: ignore[arg-type]
                    reservation_id=active_res[0],  # type: ignore[arg-type]
                )
            else:
                governance.mark_reservation_uncertain(active_res[0])  # type: ignore[arg-type]
            active_res[0], active_res[1], active_res[2] = None, 0, 0
            attempt_dispatched[0] = False

        attempt_counter = [1]
        attempt_dispatched = [False]

        def _authorize_fallback(attempt) -> None:  # type: ignore[no-untyped-def]
            if attempt.connection_id is not None:
                conn = service._store.get_connection(attempt.connection_id, tenant_id=tenant_id)
                if conn is None:
                    raise HTTPException(
                        status_code=503,
                        detail="Fallback connection is no longer available.",
                    )
                service._require_eligible_saved_model(
                    record=conn,
                    model=attempt.model,
                    capability="chat",
                    tenant_id=tenant_id,
                    project_id=project_id,
                    allowed_models=(
                        list(effective_policy_obj.allowed_models)
                        if effective_policy_obj.allowed_models is not None
                        else None
                    ),
                    allowed_providers=(
                        list(effective_policy_obj.allowed_providers)
                        if effective_policy_obj.allowed_providers is not None
                        else None
                    ),
                    input_tokens=input_tokens,
                    max_output_tokens=effective_max_tokens,
                )
            if key_record is None:
                return
            if active_res[0] is not None:
                governance.release_reservation(
                    key_record.id,
                    active_res[1],  # type: ignore[arg-type]
                    reserved_tokens=active_res[2],  # type: ignore[arg-type]
                    reservation_id=active_res[0],  # type: ignore[arg-type]
                )
                active_res[0], active_res[1], active_res[2] = None, 0, 0
            attempt_dispatched[0] = False
            fresh_key = governance._require_key(key_record.id, tenant_id=key_record.tenant_id)
            if not fresh_key.is_active or fresh_key.revoked_at is not None:
                raise HTTPException(status_code=401, detail="Virtual key has been revoked.")
            attempt_counter[0] += 1
            fb_id, fb_micro, fb_tok = governance.authorize_resolved_request(
                record=fresh_key,
                resolved_model=attempt.model,
                user_id=user_id,
                input_tokens=input_tokens,
                max_output_tokens=effective_max_tokens,
                bucket_cost=tier_weight(attempt.tier),
                request_id=f"{execution_id}:att:{attempt_counter[0]}",
            )
            active_res[0], active_res[1], active_res[2] = fb_id, fb_micro, fb_tok

        flight_token: str | None = None
        acquire_flight = getattr(service._cache, "acquire_flight_lock", None)
        release_flight = getattr(service._cache, "release_flight_lock", None)
        if cache_key and acquire_flight is not None:
            flight_token = await _run_db(acquire_flight, cache_key)
            if flight_token is None:
                for _ in range(4):
                    await asyncio.sleep(0.05)
                    rechecked, _ = await _run_db(
                        service.lookup_cached_completion,
                        payload,
                        target_model=resolved_model,
                        tenant_id=tenant_id,
                        project_id=project_id,
                        messages=effective_messages,
                        max_tokens=effective_max_tokens,
                        extra_cache_params=extra_cache_params,
                        decision=decision,
                        allow_caching=effective_policy_obj.allow_caching,
                        authorization_scope=str(key_record.id) if key_record else "anonymous",
                    )
                    if rechecked is not None:
                        await _release_async()
                        response.headers["X-Cache"] = "HIT"
                        return rechecked

        try:
            with obs.start_span(
                "llm.chat.completion",
                attributes={"llm.model": resolved_model, "llm.tenant_id": tenant_id},
            ):
                t_q = time.perf_counter()
                async with workload_guard.acquire("chat"), fair_scheduler.admit(tenant_id):
                    obs.record_queue_wait(
                        workload="chat",
                        duration_ms=(time.perf_counter() - t_q) * 1000.0,
                        outcome="admitted",
                    )
                    t_lock = time.perf_counter()
                    async with concurrency.acquire(key=concurrency_key, key_limit=key_conc_limit):
                        obs.record_lock_wait(
                            lock_scope="concurrency",
                            duration_ms=(time.perf_counter() - t_lock) * 1000.0,
                            outcome="acquired",
                        )
                        result, provider_code = await service.execute_chat_completion(
                            payload,
                            target_model=resolved_model,
                            cache_key=cache_key,
                            tenant_id=tenant_id,
                            project_id=project_id,
                            authorization_scope=str(key_record.id) if key_record else "anonymous",
                            allowed_providers=allowed_providers,
                            messages=effective_messages,
                            max_tokens=effective_max_tokens,
                            decision=decision,
                            on_attempt_dispatch=_on_dispatch,
                            authorize_fallback=_authorize_fallback,
                            on_attempt_failed=_on_attempt_failed,
                        )
        finally:
            if flight_token is not None and cache_key and release_flight is not None:
                await _run_db_shielded(release_flight, cache_key, flight_token)
        reservation_id = active_res[0]  # type: ignore[assignment]
        reserved_micro_usd = active_res[1]  # type: ignore[assignment]
        reserved_tokens = active_res[2]  # type: ignore[assignment]
    except HTTPException as exc:
        provider_exc = exc.__cause__
        confirmed_unbilled = isinstance(provider_exc, ProviderError) and (
            provider_exc.billing_outcome
            in (BillingOutcome.NOT_DISPATCHED, BillingOutcome.CONFIRMED_NOT_BILLED)
        )
        if not attempt_dispatched[0] or confirmed_unbilled:
            await _release_async()
        else:
            await _run_db_shielded(governance.mark_reservation_uncertain, active_res[0])  # type: ignore[arg-type]
        raise
    except BaseException:
        # BaseException, not Exception: a client disconnect raises CancelledError.
        if attempt_dispatched[0]:
            await _run_db_shielded(governance.mark_reservation_uncertain, active_res[0])  # type: ignore[arg-type]
        else:
            await _release_async()
        raise

    response.headers["X-Routed-Task"] = routed_task
    response.headers["X-Routed-Role"] = selected_role
    response.headers["X-Prompt-Policy-Applied"] = str(policy_applied).lower()
    response.headers["X-Query-Rewritten"] = str(rewrite_result.rewritten).lower()
    response.headers["X-Intelligence-Policy"] = effective_policy_obj.intelligence_policy
    response.headers["X-Prompt-Compressed"] = str(compress_result.applied).lower()
    response.headers["X-Tokens-Saved-Est"] = str(
        max(0, rewrite_result.original_tokens - rewrite_result.rewritten_tokens)
        + compress_result.tokens_saved
    )
    response.headers["X-Route-Reason"] = (
        decision.explanation.selection_reason
        if decision.explanation
        else f"profile={payload.routing_profile}"
    )
    response.headers["X-Routed-Model"] = result.model
    response.headers["X-Cache"] = "MISS"
    response.headers["X-Usage-Source"] = UsageSource.PROVIDER_REPORTED.value
    obs.record_llm_generation(
        tenant_id=tenant_id,
        project_id=project_id,
        user_id=user_id,
        model=result.model,
        routed_task=routed_task,
        routed_role=selected_role,
        cache_hit=False,
        prompt_tokens=result.usage.prompt_tokens,
        completion_tokens=result.usage.completion_tokens,
        total_tokens=result.usage.total_tokens,
        latency_ms=(time.perf_counter() - started) * 1000.0,
    )

    if key_record is not None:
        await asyncio.to_thread(
            governance.settle_usage,
            record=key_record,
            user_id=user_id,
            model=result.model,
            provider_code=provider_code,
            prompt_tokens=result.usage.prompt_tokens,
            completion_tokens=result.usage.completion_tokens,
            total_tokens=result.usage.total_tokens,
            reserved_micro_usd=reserved_micro_usd,
            reserved_tokens=reserved_tokens,
            reservation_id=reservation_id,
        )
    return result


@router.post("/embeddings", response_model=EmbeddingResponse)
async def create_embeddings(
    payload: EmbeddingRequest,
    service: InferenceServiceDep,
    governance: GovernanceServiceDep,
    concurrency: ConcurrencyDep,
    fair_scheduler: FairSchedulerDep,
    workload_guard: WorkloadGuardDep,
    authorization: str | None = Header(default=None),
    x_user_id: str | None = Header(default=None),
) -> EmbeddingResponse:
    """Unified embeddings endpoint with batch bounds, TPM, and atomic reservation."""
    settings = get_settings()
    key_record = await asyncio.to_thread(
        _authenticate_if_applicable, governance=governance, authorization=authorization
    )
    if key_record is not None and not settings.trust_user_id_header:
        user_id = key_record.owner_user_id
    else:
        user_id = x_user_id or payload.user or "anonymous"

    inputs = [payload.input] if isinstance(payload.input, str) else payload.input
    input_tokens = validate_embeddings_input(inputs)
    tenant_id = key_record.tenant_id if key_record else "default"
    allowed_providers = key_record.allowed_providers or None if key_record else None
    decision = await asyncio.to_thread(
        service.resolve_embedding_decision,
        requested_model=payload.model,
        allowed_providers=allowed_providers,
        tenant_id=tenant_id,
        project_id=key_record.project_id if key_record else "default",
        virtual_key_id=str(key_record.id) if key_record else None,
        allowed_models=key_record.allowed_models or None if key_record else None,
        input_tokens=input_tokens,
        connection_id=payload.connection_id,
    )

    reservation_id: UUID | None = None
    reserved_micro_usd = 0
    reserved_tokens = 0
    if key_record is not None:
        reservation_id, reserved_micro_usd, reserved_tokens = await asyncio.to_thread(
            governance.authorize_resolved_request,
            record=key_record,
            resolved_model=decision.model,
            user_id=user_id,
            input_tokens=input_tokens,
            max_output_tokens=0,
        )

    concurrency_key = str(key_record.id) if key_record else "anonymous"
    key_conc_limit = key_record.max_concurrent_requests if key_record else None
    emb_scopes: list[tuple[str, int, int]] = [
        ("global", settings.global_rpm_limit, 1),
        (f"tenant:{tenant_id}", settings.tenant_rpm_limit, 1),
        ("workload:embeddings", settings.global_rpm_limit, 1),
        (f"model:{decision.model}", settings.model_rpm_limit, 1),
    ]
    if decision.connection_id is not None:
        emb_scopes.append((f"conn:{decision.connection_id}", settings.connection_rpm_limit, 1))
    await _run_db(_enforce_hierarchical_quotas, emb_scopes, request_id=str(uuid4()))

    dispatched = False
    try:
        if reservation_id is not None and not await asyncio.to_thread(
            governance.mark_reservation_in_flight, reservation_id
        ):
            raise HTTPException(
                status_code=409,
                detail="Budget reservation expired before dispatch.",
            )
        async with (
            workload_guard.acquire("embeddings"),
            fair_scheduler.admit(tenant_id),
            concurrency.acquire(key=concurrency_key, key_limit=key_conc_limit),
        ):
            dispatched = True
            result, provider_code = await service.create_embeddings(
                payload,
                tenant_id=tenant_id,
                allowed_providers=allowed_providers,
                decision=decision,
            )
    except BaseException as exc:
        # BaseException, not Exception: a client disconnect raises CancelledError.
        if key_record is not None:
            provider_exc = exc.__cause__ if isinstance(exc, HTTPException) else exc
            confirmed_unbilled = isinstance(provider_exc, ProviderError) and (
                provider_exc.billing_outcome
                in (BillingOutcome.NOT_DISPATCHED, BillingOutcome.CONFIRMED_NOT_BILLED)
            )
            if not dispatched or confirmed_unbilled:
                await _run_db_shielded(
                    governance.release_reservation,
                    key_record.id,
                    reserved_micro_usd,
                    reserved_tokens=reserved_tokens,
                    reservation_id=reservation_id,
                )
            else:
                await _run_db_shielded(governance.mark_reservation_uncertain, reservation_id)
        raise

    if key_record is not None:
        total_tok = result.usage.total_tokens or estimate_tokens(" ".join(inputs))
        await asyncio.to_thread(
            governance.settle_usage,
            record=key_record,
            user_id=user_id,
            model=result.model,
            provider_code=provider_code,
            prompt_tokens=result.usage.prompt_tokens or total_tok,
            completion_tokens=0,
            total_tokens=total_tok,
            reserved_micro_usd=reserved_micro_usd,
            reserved_tokens=reserved_tokens,
            reservation_id=reservation_id,
        )
    return result
