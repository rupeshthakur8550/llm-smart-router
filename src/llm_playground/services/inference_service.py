import json
from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import HTTPException

from llm_playground.api.base import BaseLLMProvider, ProviderError
from llm_playground.api.factory import create_provider_adapter
from llm_playground.api.registry import get_provider
from llm_playground.config import Settings
from llm_playground.dao.base import ConnectionDAO
from llm_playground.helpers.circuit_breaker import ProviderCircuitBreaker
from llm_playground.helpers.prompt_guard import validate_prompt_hygiene
from llm_playground.helpers.query_router import (
    RequestIntent,
    classify_query_intent,
    infer_model_tier,
    select_model_for_capabilities,
    select_model_for_tier,
)
from llm_playground.helpers.response_cache import TTLCache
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

    def _resolve_adapter(
        self,
        *,
        model: str,
        connection_id: UUID | None,
        tenant_id: str = "default",
        allowed_providers: list[str] | None = None,
    ) -> BaseLLMProvider:
        if connection_id is not None:
            record = self._store.get_connection(connection_id, tenant_id=tenant_id)
            if record is None:
                raise HTTPException(status_code=404, detail="Connection not found.")
            if allowed_providers and record.provider_code not in allowed_providers:
                raise HTTPException(
                    status_code=403, detail="Provider is not permitted for this key."
                )
            return self._connection_service.get_adapter_for_record(record)

        matched = self._store.find_connection_for_model(
            model, tenant_id=tenant_id, allowed_providers=allowed_providers
        )
        if matched is not None:
            return self._connection_service.get_adapter_for_record(matched)

        tenant_conns = self._store.list_connections(tenant_id=tenant_id)
        if tenant_conns:
            eligible = [
                c
                for c in tenant_conns
                if not allowed_providers or c.provider_code in allowed_providers
            ]
            if not eligible:
                raise HTTPException(
                    status_code=403, detail="Provider is not permitted for this key."
                )
            return self._connection_service.get_adapter_for_record(eligible[0])

        if self._settings.openai_api_key:
            if allowed_providers and "openai" not in allowed_providers:
                raise HTTPException(
                    status_code=403, detail="Provider is not permitted for this key."
                )
            spec = get_provider("openai")
            assert spec is not None
            return create_provider_adapter(
                spec=spec,
                api_key=self._settings.openai_api_key,
                base_url=self._settings.openai_base_url,
                timeout=self._settings.request_timeout_seconds,
            )

        raise HTTPException(
            status_code=400,
            detail="No LLM connection or default API key is configured.",
        )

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
        elif allowed_models:
            if allowed_providers and "openai" not in allowed_providers:
                raise HTTPException(
                    status_code=403, detail="Provider is not permitted for this key."
                )
            model = select_model_for_tier(
                tier=resolved_intent.tier,
                available_models=allowed_models,
                default_model=self._settings.default_model,
            )
        else:
            if allowed_providers and "openai" not in allowed_providers:
                raise HTTPException(
                    status_code=403, detail="Provider is not permitted for this key."
                )
            model = self._settings.default_model
        return model, resolved_intent.task, resolved_intent.tier

    def check_provider_policy(
        self,
        *,
        model: str,
        connection_id: UUID | None,
        tenant_id: str,
        allowed_providers: list[str] | None,
    ) -> None:
        """Reject forbidden or cross-tenant providers before reservation or upstream work."""
        if connection_id is not None:
            connection = self._store.get_connection(connection_id, tenant_id=tenant_id)
            if connection is None:
                raise HTTPException(status_code=404, detail="Connection not found.")
            provider = connection.provider_code
        else:
            connection = self._store.find_connection_for_model(
                model, tenant_id=tenant_id, allowed_providers=allowed_providers
            )
            if connection is None:
                connections = self._store.list_connections(tenant_id=tenant_id)
                eligible = [
                    c
                    for c in connections
                    if not allowed_providers or c.provider_code in allowed_providers
                ]
                provider = (
                    eligible[0].provider_code
                    if eligible
                    else connections[0].provider_code
                    if connections
                    else "openai"
                )
            else:
                provider = connection.provider_code
        if allowed_providers and provider not in allowed_providers:
            raise HTTPException(status_code=403, detail="Provider is not permitted for this key.")

    def resolve_model(
        self,
        *,
        requested_model: str,
        messages: list[dict[str, str]],
        allowed_models: list[str] | None = None,
        allowed_providers: list[str] | None = None,
        connection_id: UUID | None = None,
        tenant_id: str = "default",
    ) -> str:
        """Resolve 'auto' using 6-bucket task routing across available models."""
        model, _, _ = self.resolve_route(
            requested_model=requested_model,
            messages=messages,
            allowed_models=allowed_models,
            allowed_providers=allowed_providers,
            connection_id=connection_id,
            tenant_id=tenant_id,
        )
        return model

    def lookup_cached_completion(
        self,
        payload: ChatCompletionRequest,
        *,
        allowed_models: list[str] | None = None,
        allowed_providers: list[str] | None = None,
        tenant_id: str = "default",
        project_id: str = "default",
        messages_override: list[dict[str, str]] | None = None,
        max_tokens_override: int | None = None,
        intent: RequestIntent | None = None,
        extra_cache_params: dict[str, object] | None = None,
    ) -> tuple[ChatCompletionResponse | None, str, str, str]:
        """Validate hygiene, resolve route, and check cache BEFORE acquiring bulkhead/circuit."""
        messages = messages_override or [
            {"role": m.role, "content": m.content} for m in payload.messages
        ]
        validate_prompt_hygiene(messages)
        target_model, task, _ = self.resolve_route(
            requested_model=payload.model,
            messages=messages,
            allowed_models=allowed_models,
            allowed_providers=allowed_providers,
            tenant_id=tenant_id,
            connection_id=payload.connection_id,
            intent=intent,
        )

        effective_max_tokens = (
            max_tokens_override if max_tokens_override is not None else payload.max_tokens
        )
        cacheable = self._cache is not None and payload.temperature <= 0.01
        cache_key = (
            TTLCache.make_key(
                tenant_id=tenant_id,
                project_id=project_id,
                connection_id=str(payload.connection_id or ""),
                model=target_model,
                messages=messages,
                temperature=payload.temperature,
                max_tokens=effective_max_tokens,
                extra_params=extra_cache_params,
            )
            if cacheable
            else ""
        )
        if cacheable and self._cache is not None:
            cached = self._cache.get(cache_key)
            if isinstance(cached, ChatCompletionResponse):
                return cached, task, target_model, cache_key
        return None, task, target_model, cache_key

    async def execute_chat_completion(
        self,
        payload: ChatCompletionRequest,
        *,
        target_model: str,
        cache_key: str,
        tenant_id: str = "default",
        allowed_providers: list[str] | None = None,
        messages_override: list[dict[str, str]] | None = None,
        max_tokens_override: int | None = None,
    ) -> ChatCompletionResponse:
        """Execute upstream chat completion guarded by tenant-scoped circuit breaker."""
        messages = messages_override or [
            {"role": m.role, "content": m.content} for m in payload.messages
        ]
        effective_max_tokens = (
            max_tokens_override if max_tokens_override is not None else payload.max_tokens
        )
        adapter = self._resolve_adapter(
            model=target_model,
            connection_id=payload.connection_id,
            tenant_id=tenant_id,
            allowed_providers=allowed_providers,
        )
        cb_key = f"{tenant_id}:{payload.connection_id or target_model}"
        if not self._circuit_breaker.allow_request(cb_key):
            raise HTTPException(
                status_code=503,
                detail="Upstream provider circuit is OPEN due to recent failures.",
            )
        try:
            result = await adapter.chat_completion(
                model=target_model,
                messages=messages,
                temperature=payload.temperature,
                max_tokens=effective_max_tokens,
            )
            self._circuit_breaker.record_success(cb_key)
        except ProviderError as exc:
            if exc.status_code >= 500:
                self._circuit_breaker.record_failure(cb_key)
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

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
            self._cache.set(cache_key, response)
        return response

    async def chat_completion_with_meta(
        self,
        payload: ChatCompletionRequest,
        *,
        allowed_models: list[str] | None = None,
        tenant_id: str = "default",
        project_id: str = "default",
    ) -> tuple[ChatCompletionResponse, str, bool]:
        cached, task, target_model, cache_key = self.lookup_cached_completion(
            payload,
            allowed_models=allowed_models,
            tenant_id=tenant_id,
            project_id=project_id,
        )
        if cached is not None:
            return cached, task, True
        response = await self.execute_chat_completion(
            payload,
            target_model=target_model,
            cache_key=cache_key,
            tenant_id=tenant_id,
        )
        return response, task, False

    async def chat_completion(
        self,
        payload: ChatCompletionRequest,
        *,
        allowed_models: list[str] | None = None,
    ) -> ChatCompletionResponse:
        response, _, _ = await self.chat_completion_with_meta(
            payload,
            allowed_models=allowed_models,
        )
        return response

    async def stream_chat_completion(
        self,
        payload: ChatCompletionRequest,
        *,
        allowed_models: list[str] | None = None,
        allowed_providers: list[str] | None = None,
        tenant_id: str = "default",
        messages_override: list[dict[str, str]] | None = None,
        max_tokens_override: int | None = None,
    ) -> AsyncIterator[str]:
        messages = messages_override or [
            {"role": m.role, "content": m.content} for m in payload.messages
        ]
        effective_max_tokens = (
            max_tokens_override if max_tokens_override is not None else payload.max_tokens
        )
        target_model = self.resolve_model(
            requested_model=payload.model,
            messages=messages,
            allowed_models=allowed_models,
            allowed_providers=allowed_providers,
            connection_id=payload.connection_id,
            tenant_id=tenant_id,
        )
        adapter = self._resolve_adapter(
            model=target_model,
            connection_id=payload.connection_id,
            tenant_id=tenant_id,
            allowed_providers=allowed_providers,
        )
        try:
            async for delta in adapter.stream_completion(
                model=target_model,
                messages=messages,
                temperature=payload.temperature,
                max_tokens=effective_max_tokens,
            ):
                event = {
                    "object": "chat.completion.chunk",
                    "model": target_model,
                    "choices": [{"index": 0, "delta": {"content": delta}}],
                }
                yield f"data: {json.dumps(event)}\n\n"
            yield "data: [DONE]\n\n"
        except ProviderError as exc:
            error_payload = json.dumps({"error": {"code": exc.code, "message": exc.message}})
            yield f"data: {error_payload}\n\n"

    async def create_embeddings(
        self,
        payload: EmbeddingRequest,
        *,
        tenant_id: str = "default",
        allowed_providers: list[str] | None = None,
    ) -> EmbeddingResponse:
        self.check_provider_policy(
            model=payload.model,
            connection_id=payload.connection_id,
            tenant_id=tenant_id,
            allowed_providers=allowed_providers,
        )
        adapter = self._resolve_adapter(
            model=payload.model,
            connection_id=payload.connection_id,
            tenant_id=tenant_id,
            allowed_providers=allowed_providers,
        )
        inputs = [payload.input] if isinstance(payload.input, str) else payload.input
        try:
            result = await adapter.create_embeddings(model=payload.model, inputs=inputs)
        except ProviderError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

        return EmbeddingResponse(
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
