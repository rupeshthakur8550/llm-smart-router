import asyncio
import json
import logging
from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import HTTPException

from llm_playground.api.base import BaseLLMProvider, ProviderError
from llm_playground.api.factory import create_provider_adapter
from llm_playground.api.registry import get_provider
from llm_playground.config import Settings
from llm_playground.dao.base import ConnectionDAO, ConnectionRecord
from llm_playground.helpers.circuit_breaker import ProviderCircuitBreaker
from llm_playground.helpers.query_router import (
    RequestIntent,
    classify_query_intent,
    infer_model_tier,
    select_model_for_capabilities,
    select_model_for_tier,
)
from llm_playground.helpers.response_cache import TTLCache
from llm_playground.helpers.security import SecurityError, assert_public_egress
from llm_playground.schemas.completions import (
    ChatCompletionChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    EmbeddingDataItem,
    EmbeddingRequest,
    EmbeddingResponse,
    UsageStats,
)
from llm_playground.services.connection_service import ConnectionService

_FORBIDDEN_PROVIDER = "Provider is not permitted for this key."
_ENV_PROVIDER = "openai"
_log = logging.getLogger(__name__)


def _upstream_http_error(exc: ProviderError) -> HTTPException:
    """Map an upstream error to a client-safe HTTPException, logging the raw detail (CWE-209)."""
    _log.warning("upstream provider error [%s %s]: %s", exc.status_code, exc.code, exc.message)
    return HTTPException(status_code=exc.status_code, detail=exc.safe_detail)


class InferenceService:
    """Unified inference router across saved connections or default .env settings."""

    def __init__(
        self,
        *,
        dao: ConnectionDAO,
        connection_service: ConnectionService,
        settings: Settings,
        cache: TTLCache | None = None,
        circuit_breaker: ProviderCircuitBreaker | None = None,
    ) -> None:
        self._store = dao
        self._connection_service = connection_service
        self._settings = settings
        self._cache = cache
        self._circuit_breaker = circuit_breaker or ProviderCircuitBreaker()

    def _select_connection(
        self,
        *,
        model: str,
        connection_id: UUID | None,
        tenant_id: str,
        allowed_providers: list[str] | None,
    ) -> ConnectionRecord | None:
        """Pick the saved connection serving `model`; None means the .env bootstrap provider.

        Single source of truth for policy checks and execution, so both always agree.
        """
        if connection_id is not None:
            record = self._store.get_connection(connection_id, tenant_id=tenant_id)
            if record is None:
                raise HTTPException(status_code=404, detail="Connection not found.")
            if allowed_providers and record.provider_code not in allowed_providers:
                raise HTTPException(status_code=403, detail=_FORBIDDEN_PROVIDER)
            return record

        matched = self._store.find_connection_for_model(
            model, tenant_id=tenant_id, allowed_providers=allowed_providers
        )
        if matched is not None:
            return matched

        if self._store.list_connections(tenant_id=tenant_id):
            # The model exists only on a provider this key may not use.
            if allowed_providers and self._store.find_connection_for_model(
                model, tenant_id=tenant_id
            ):
                raise HTTPException(status_code=403, detail=_FORBIDDEN_PROVIDER)
            raise HTTPException(
                status_code=404,
                detail=(
                    f"Model '{model}' is not available on any saved connection. "
                    "Sync the connection or pass connection_id explicitly."
                ),
            )

        if allowed_providers and _ENV_PROVIDER not in allowed_providers:
            raise HTTPException(status_code=403, detail=_FORBIDDEN_PROVIDER)
        return None

    def _resolve_target(
        self,
        *,
        model: str,
        connection_id: UUID | None,
        tenant_id: str,
        allowed_providers: list[str] | None,
    ) -> tuple[BaseLLMProvider, str, str]:
        """Return (adapter, provider_code, circuit_key). Sync: call via asyncio.to_thread."""
        record = self._select_connection(
            model=model,
            connection_id=connection_id,
            tenant_id=tenant_id,
            allowed_providers=allowed_providers,
        )
        if record is not None:
            adapter = self._connection_service.get_adapter_for_record(record)
            return adapter, record.provider_code, f"{tenant_id}:{record.id}"

        if not self._settings.openai_api_key:
            raise HTTPException(
                status_code=400,
                detail="No LLM connection or default API key is configured.",
            )
        spec = get_provider(_ENV_PROVIDER)
        assert spec is not None
        try:
            assert_public_egress(
                self._settings.openai_base_url,
                allow_private=self._settings.allow_private_base_urls,
            )
        except SecurityError as exc:
            raise HTTPException(
                status_code=502, detail="Provider endpoint is not permitted."
            ) from exc
        adapter = create_provider_adapter(
            spec=spec,
            api_key=self._settings.openai_api_key,
            base_url=self._settings.openai_base_url,
            timeout=self._settings.request_timeout_seconds,
            allow_private_base_urls=self._settings.allow_private_base_urls,
        )
        return adapter, _ENV_PROVIDER, f"{tenant_id}:env:{_ENV_PROVIDER}"

    async def _guard_circuit(self, cb_key: str) -> None:
        if not await asyncio.to_thread(self._circuit_breaker.allow_request, cb_key):
            raise HTTPException(
                status_code=503,
                detail="Upstream provider circuit is OPEN due to recent failures.",
            )

    async def _record_outcome(self, cb_key: str, exc: ProviderError | None) -> None:
        if exc is None:
            await asyncio.to_thread(self._circuit_breaker.record_success, cb_key)
        elif exc.status_code >= 500:
            await asyncio.to_thread(self._circuit_breaker.record_failure, cb_key)

    def resolve_route(
        self,
        *,
        requested_model: str,
        messages: list[dict[str, str]],
        allowed_models: list[str] | None = None,
        allowed_providers: list[str] | None = None,
        tenant_id: str = "default",
        connection_id: UUID | None = None,
        intent: RequestIntent | None = None,
    ) -> tuple[str, str, str]:
        """Return (resolved_model, task_bucket, tier) using a single RequestIntent."""
        resolved_intent = intent or classify_query_intent(messages)
        if requested_model != "auto":
            self.check_provider_policy(
                model=requested_model,
                connection_id=connection_id,
                tenant_id=tenant_id,
                allowed_providers=allowed_providers,
            )
            return (
                requested_model,
                resolved_intent.task,
                infer_model_tier(requested_model),
            )

        if connection_id is not None:
            connection = self._store.get_connection(connection_id, tenant_id=tenant_id)
            if connection is None:
                raise HTTPException(status_code=404, detail="Connection not found.")
            models = self._store.list_models(connection_id=connection_id)
        else:
            models = self._store.list_models(tenant_id=tenant_id)

        if models or connection_id is not None or self._store.list_connections(tenant_id=tenant_id):
            candidates = [
                (m.model_id, m.access_status)
                for m in models
                if m.is_enabled
                and m.access_status == "VERIFIED"
                and m.capabilities.get("chat", True)
                and (allowed_models is None or m.model_id in allowed_models)
                and (not allowed_providers or m.provider_code in allowed_providers)
            ]
            if not candidates:
                raise HTTPException(
                    status_code=503,
                    detail="No verified chat model is available for this request.",
                )
            model = select_model_for_capabilities(
                tier=resolved_intent.tier,
                candidate_models=candidates,
                default_model=self._settings.default_model,
            )
        else:
            if allowed_providers and _ENV_PROVIDER not in allowed_providers:
                raise HTTPException(status_code=403, detail=_FORBIDDEN_PROVIDER)
            model = (
                select_model_for_tier(
                    tier=resolved_intent.tier,
                    available_models=allowed_models,
                    default_model=self._settings.default_model,
                )
                if allowed_models
                else self._settings.default_model
            )
        return model, resolved_intent.task, resolved_intent.tier

    def check_provider_policy(
        self,
        *,
        model: str,
        connection_id: UUID | None,
        tenant_id: str,
        allowed_providers: list[str] | None,
    ) -> None:
        """Reject forbidden, unknown, or cross-tenant targets before any reservation."""
        self._select_connection(
            model=model,
            connection_id=connection_id,
            tenant_id=tenant_id,
            allowed_providers=allowed_providers,
        )

    def lookup_cached_completion(
        self,
        payload: ChatCompletionRequest,
        *,
        target_model: str,
        tenant_id: str,
        project_id: str,
        messages: list[dict[str, str]],
        max_tokens: int | None,
        extra_cache_params: dict[str, object] | None = None,
    ) -> tuple[ChatCompletionResponse | None, str]:
        """Return (cached_response_or_None, cache_key) for an already-resolved route."""
        if self._cache is None or payload.temperature > 0.01:
            return None, ""
        cache_key = TTLCache.make_key(
            tenant_id=tenant_id,
            project_id=project_id,
            connection_id=str(payload.connection_id or ""),
            model=target_model,
            messages=messages,
            temperature=payload.temperature,
            max_tokens=max_tokens,
            extra_params=extra_cache_params,
        )
        cached = self._cache.get(cache_key)
        if isinstance(cached, ChatCompletionResponse):
            return cached, cache_key
        return None, cache_key

    async def execute_chat_completion(
        self,
        payload: ChatCompletionRequest,
        *,
        target_model: str,
        cache_key: str,
        tenant_id: str,
        allowed_providers: list[str] | None,
        messages: list[dict[str, str]],
        max_tokens: int | None,
    ) -> tuple[ChatCompletionResponse, str]:
        """Execute upstream chat completion; returns (response, provider_code)."""
        adapter, provider_code, cb_key = await asyncio.to_thread(
            self._resolve_target,
            model=target_model,
            connection_id=payload.connection_id,
            tenant_id=tenant_id,
            allowed_providers=allowed_providers,
        )
        await self._guard_circuit(cb_key)
        try:
            result = await adapter.chat_completion(
                model=target_model,
                messages=messages,
                temperature=payload.temperature,
                max_tokens=max_tokens,
            )
        except ProviderError as exc:
            await self._record_outcome(cb_key, exc)
            raise _upstream_http_error(exc) from exc
        await self._record_outcome(cb_key, None)

        response = ChatCompletionResponse(
            id=result.id,
            model=result.model,
            choices=[
                ChatCompletionChoice(
                    index=0,
                    message=ChatMessage(role="assistant", content=result.content),
                    finish_reason=result.finish_reason,
                )
            ],
            usage=UsageStats(
                prompt_tokens=result.prompt_tokens,
                completion_tokens=result.completion_tokens,
                total_tokens=result.total_tokens,
            ),
        )
        if cache_key and self._cache is not None:
            # Off-loop: a Redis cache write must not block the event loop (in-memory is cheap).
            await asyncio.to_thread(self._cache.set, cache_key, response)
        return response, provider_code

    async def open_stream(
        self,
        payload: ChatCompletionRequest,
        *,
        target_model: str,
        tenant_id: str,
        allowed_providers: list[str] | None,
        messages: list[dict[str, str]],
        max_tokens: int | None,
    ) -> tuple[str, AsyncIterator[str]]:
        """Resolve the target up front (so errors are real HTTP statuses), then stream SSE.

        Returns (provider_code, event_iterator). The iterator raises ProviderError on
        upstream failure so the caller can emit an error event and mark the request failed.
        """
        adapter, provider_code, cb_key = await asyncio.to_thread(
            self._resolve_target,
            model=target_model,
            connection_id=payload.connection_id,
            tenant_id=tenant_id,
            allowed_providers=allowed_providers,
        )
        await self._guard_circuit(cb_key)

        async def _events() -> AsyncIterator[str]:
            try:
                async for delta in adapter.stream_completion(
                    model=target_model,
                    messages=messages,
                    temperature=payload.temperature,
                    max_tokens=max_tokens,
                ):
                    event = {
                        "object": "chat.completion.chunk",
                        "model": target_model,
                        "choices": [{"index": 0, "delta": {"content": delta}}],
                    }
                    yield f"data: {json.dumps(event)}\n\n"
            except ProviderError as exc:
                await self._record_outcome(cb_key, exc)
                _log.warning(
                    "upstream stream error [%s %s]: %s", exc.status_code, exc.code, exc.message
                )
                raise
            await self._record_outcome(cb_key, None)
            yield "data: [DONE]\n\n"

        return provider_code, _events()

    async def create_embeddings(
        self,
        payload: EmbeddingRequest,
        *,
        tenant_id: str,
        allowed_providers: list[str] | None,
    ) -> tuple[EmbeddingResponse, str]:
        """Create embeddings; returns (response, provider_code)."""
        adapter, provider_code, _ = await asyncio.to_thread(
            self._resolve_target,
            model=payload.model,
            connection_id=payload.connection_id,
            tenant_id=tenant_id,
            allowed_providers=allowed_providers,
        )
        inputs = [payload.input] if isinstance(payload.input, str) else payload.input
        try:
            result = await adapter.create_embeddings(model=payload.model, inputs=inputs)
        except ProviderError as exc:
            raise _upstream_http_error(exc) from exc

        response = EmbeddingResponse(
            model=result.model,
            data=[
                EmbeddingDataItem(index=idx, embedding=vec)
                for idx, vec in enumerate(result.embeddings)
            ],
            usage=UsageStats(
                prompt_tokens=result.prompt_tokens,
                completion_tokens=0,
                total_tokens=result.total_tokens,
            ),
        )
        return response, provider_code
