import asyncio
import json
import time
from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Response
from fastapi.responses import StreamingResponse

from llm_playground.api.base import ProviderError
from llm_playground.config import get_settings
from llm_playground.dao.base import VirtualKeyRecord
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
from llm_playground.prompts.composer import compose_messages
from llm_playground.prompts.registry import PROMPT_PROFILES
from llm_playground.routers.deps import (
    ConcurrencyDep,
    GovernanceServiceDep,
    InferenceServiceDep,
    ObservabilityDep,
)
from llm_playground.schemas.completions import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    EmbeddingRequest,
    EmbeddingResponse,
)

router = APIRouter(prefix="/v1", tags=["Unified Inference"])

_STREAM_TIMEOUT_SECONDS = 120.0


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

    key_policy = key_record.prompt_policy if key_record else "raw"
    effective_policy = key_policy if key_policy != "raw" else (payload.prompt_policy or "raw")
    effective_messages, effective_max_tokens, applied_profile, policy_applied = compose_messages(
        messages=raw_messages,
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
    tenant_id = key_record.tenant_id if key_record else "default"
    project_id = key_record.project_id if key_record else "default"
    allowed_models = key_record.allowed_models if key_record else None
    allowed_providers = key_record.allowed_providers if key_record else None
    resolved_model, routed_task, routed_tier = await asyncio.to_thread(
        service.resolve_route,
        requested_model=payload.model,
        messages=raw_messages,
        allowed_models=allowed_models,
        allowed_providers=allowed_providers,
        tenant_id=tenant_id,
        connection_id=payload.connection_id,
        intent=intent,
    )
    tier = routed_tier if payload.model == "auto" else infer_model_tier(resolved_model)

    # 4. Post-route allowlist, input/output bounds, budget reservation & RPM/TPM
    reservation_id: UUID | None = None
    reserved_micro_usd = 0
    reserved_tokens = 0
    if key_record is not None:
        reservation_id, reserved_micro_usd, reserved_tokens = await asyncio.to_thread(
            governance.authorize_resolved_request,
            record=key_record,
            resolved_model=resolved_model,
            user_id=user_id,
            input_tokens=input_tokens,
            max_output_tokens=effective_max_tokens,
            bucket_cost=tier_weight(tier),
        )

    def _release() -> None:
        # Deliberately synchronous: it must run even while the task is being cancelled
        # (client disconnect), where a further await could be cancelled too.
        if key_record is not None:
            governance.release_reservation(
                key_record.id,
                reserved_micro_usd,
                reserved_tokens=reserved_tokens,
                reservation_id=reservation_id,
            )

    concurrency_key = str(key_record.id) if key_record else "anonymous"
    key_conc_limit = key_record.max_concurrent_requests if key_record else None

    if payload.stream:
        try:
            provider_code, events = await service.open_stream(
                payload,
                target_model=resolved_model,
                tenant_id=tenant_id,
                allowed_providers=allowed_providers,
                messages=effective_messages,
                max_tokens=effective_max_tokens,
            )
        except BaseException:
            _release()
            raise

        async def _guarded_stream() -> AsyncIterator[str]:
            generated_chars = 0
            stream_status = "success"
            try:
                async with (
                    concurrency.acquire(key=concurrency_key, key_limit=key_conc_limit),
                    asyncio.timeout(_STREAM_TIMEOUT_SECONDS),
                ):
                    async for chunk in events:
                        generated_chars += len(chunk)
                        yield chunk
            except asyncio.CancelledError:
                stream_status = "client_disconnected"
                raise
            except TimeoutError:
                stream_status = "timeout"
                yield _sse_error("STREAM_TIMEOUT", "Upstream stream exceeded the time limit.")
            except ProviderError as exc:
                stream_status = "error"
                yield _sse_error(exc.code, exc.safe_detail)
            except Exception:
                stream_status = "error"
                raise
            finally:
                if key_record is not None:
                    # ponytail: estimates output as SSE chars / 4; switch to provider
                    # stream usage (stream_options.include_usage) for exact accounting.
                    est_out = max(1, generated_chars // 4) if generated_chars else 0
                    governance.settle_usage(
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

        return StreamingResponse(_guarded_stream(), media_type="text/event-stream")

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
        )
        if cached is not None:
            _release()
            response.headers["X-Routed-Task"] = routed_task
            response.headers["X-Routed-Role"] = selected_role
            response.headers["X-Prompt-Policy-Applied"] = str(policy_applied).lower()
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

        with obs.start_span(
            "llm.chat.completion",
            attributes={"llm.model": resolved_model, "llm.tenant_id": tenant_id},
        ):
            async with concurrency.acquire(key=concurrency_key, key_limit=key_conc_limit):
                result, provider_code = await service.execute_chat_completion(
                    payload,
                    target_model=resolved_model,
                    cache_key=cache_key,
                    tenant_id=tenant_id,
                    allowed_providers=allowed_providers,
                    messages=effective_messages,
                    max_tokens=effective_max_tokens,
                )
    except BaseException:
        # BaseException, not Exception: a client disconnect raises CancelledError.
        _release()
        raise

    response.headers["X-Routed-Task"] = routed_task
    response.headers["X-Routed-Role"] = selected_role
    response.headers["X-Prompt-Policy-Applied"] = str(policy_applied).lower()
    response.headers["X-Routed-Model"] = result.model
    response.headers["X-Cache"] = "MISS"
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
    allowed_providers = key_record.allowed_providers if key_record else None
    await asyncio.to_thread(
        service.check_provider_policy,
        model=payload.model,
        connection_id=payload.connection_id,
        tenant_id=tenant_id,
        allowed_providers=allowed_providers,
    )

    reservation_id: UUID | None = None
    reserved_micro_usd = 0
    reserved_tokens = 0
    if key_record is not None:
        reservation_id, reserved_micro_usd, reserved_tokens = await asyncio.to_thread(
            governance.authorize_resolved_request,
            record=key_record,
            resolved_model=payload.model,
            user_id=user_id,
            input_tokens=input_tokens,
            max_output_tokens=0,
        )

    concurrency_key = str(key_record.id) if key_record else "anonymous"
    key_conc_limit = key_record.max_concurrent_requests if key_record else None

    try:
        async with concurrency.acquire(key=concurrency_key, key_limit=key_conc_limit):
            result, provider_code = await service.create_embeddings(
                payload, tenant_id=tenant_id, allowed_providers=allowed_providers
            )
    except BaseException:
        # BaseException, not Exception: a client disconnect raises CancelledError.
        if key_record is not None:
            governance.release_reservation(
                key_record.id,
                reserved_micro_usd,
                reserved_tokens=reserved_tokens,
                reservation_id=reservation_id,
            )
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
