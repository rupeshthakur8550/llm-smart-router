import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from openai import (
    APIConnectionError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    NotFoundError,
    OpenAIError,
    PermissionDeniedError,
    RateLimitError,
)

from llm_playground.api.base import (
    BaseLLMProvider,
    ChatCompletionResult,
    DiscoveredModel,
    EmbeddingResult,
    ProviderError,
)
from llm_playground.api.capabilities import get_model_capabilities
from llm_playground.api.client_registry import client_identity, provider_client_registry
from llm_playground.api.registry import ProviderSpec
from llm_playground.helpers.egress import build_pinned_http_client, is_response_limit_error
from llm_playground.helpers.security import SecurityError


def _map_openai_error(exc: OpenAIError) -> ProviderError:
    if is_response_limit_error(exc):
        return ProviderError(
            "Upstream response violated size or encoding limits.",
            status_code=502,
            code="BAD_UPSTREAM_RESPONSE",
        )
    if isinstance(exc, AuthenticationError):
        return ProviderError(str(exc), status_code=401, code="AUTHENTICATION_FAILED")
    if isinstance(exc, PermissionDeniedError):
        return ProviderError(str(exc), status_code=403, code="ACCESS_DENIED")
    if isinstance(exc, RateLimitError):
        return ProviderError(str(exc), status_code=429, code="RATE_LIMITED")
    if isinstance(exc, (APITimeoutError, APIConnectionError)):
        return ProviderError(str(exc), status_code=503, code="UPSTREAM_UNAVAILABLE")
    return ProviderError(str(exc), status_code=502, code="PROVIDER_ERROR")


class OpenAICompatibleAdapter(BaseLLMProvider):
    """Adapter for OpenAI and OpenAI-compatible cloud or self-hosted providers."""

    def __init__(
        self,
        *,
        spec: ProviderSpec,
        api_key: str | None,
        base_url: str,
        timeout: float = 15.0,
        allow_private: bool = True,
        client_scope: str = "ephemeral",
        connection_version: int = 0,
    ) -> None:
        self._spec = spec
        self._api_key = api_key or "not-required"
        self._base_url = base_url
        self._timeout = timeout
        self._allow_private = allow_private
        self._client_scope = client_scope
        self._connection_version = connection_version

    def _new_client(self) -> AsyncOpenAI:
        try:
            http_client = build_pinned_http_client(
                self._base_url, timeout=self._timeout, allow_private=self._allow_private
            )
        except SecurityError as exc:
            raise ProviderError(str(exc), status_code=502, code="UPSTREAM_UNAVAILABLE") from exc
        kwargs: dict[str, object] = {
            "api_key": self._api_key,
            "base_url": self._base_url,
            "timeout": self._timeout,
            "max_retries": 0,
        }
        if http_client is not None:
            kwargs["http_client"] = http_client
        return AsyncOpenAI(**kwargs)  # type: ignore[arg-type]

    @asynccontextmanager
    async def _client(self) -> AsyncIterator[AsyncOpenAI]:
        key = client_identity(
            scope=self._client_scope,
            connection_version=self._connection_version,
            api_key=self._api_key,
            base_url=self._base_url,
            timeout=self._timeout,
            allow_private=self._allow_private,
        )
        async with provider_client_registry.lease(key, self._new_client) as client:
            yield client

    async def validate_connection(self) -> tuple[bool, str]:
        if self._spec.discovery_strategy == "manual" and self._spec.default_models:
            status, detail = await self.verify_model(self._spec.default_models[0])
            ok = status in {"VERIFIED", "RATE_LIMITED"}
            return ok, detail or status
        try:
            models = await self.list_models()
        except ProviderError as exc:
            return False, exc.message
        return True, f"Connected successfully ({len(models)} models discovered)."

    async def list_models(self) -> list[DiscoveredModel]:
        if self._spec.discovery_strategy == "manual" and self._spec.default_models:
            return [
                DiscoveredModel(
                    model_id=model_id,
                    display_name=model_id,
                    owned_by=self._spec.provider_code,
                    capabilities={"chat": True},
                )
                for model_id in self._spec.default_models
            ]

        try:
            async with self._client() as client:
                response = await client.models.list()
        except OpenAIError as exc:
            raise _map_openai_error(exc) from exc

        result: list[DiscoveredModel] = []
        for model in response.data:
            caps = get_model_capabilities(model.id)
            result.append(
                DiscoveredModel(
                    model_id=model.id,
                    display_name=model.id,
                    owned_by=getattr(model, "owned_by", None),
                    model_type="embedding" if caps.supports_embeddings else "chat",
                    context_window=caps.context_window,
                    capabilities=caps.to_dict(),
                )
            )
        return result

    async def verify_model(self, model_id: str) -> tuple[str, str | None]:
        try:
            async with self._client() as client:
                await client.chat.completions.create(
                    model=model_id,
                    messages=[{"role": "user", "content": "ping"}],
                    max_tokens=1,
                )
            return "VERIFIED", None
        except (AuthenticationError, PermissionDeniedError) as exc:
            return "ACCESS_DENIED", str(exc)
        except RateLimitError as exc:
            msg = str(exc).lower()
            status = "QUOTA_EXCEEDED" if "quota" in msg or "credit" in msg else "RATE_LIMITED"
            return status, str(exc)
        except NotFoundError as exc:
            return "UNAVAILABLE", str(exc)
        except OpenAIError as exc:
            return "UNAVAILABLE", str(exc)

    async def chat_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> ChatCompletionResult:
        kwargs: dict[str, object] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens

        try:
            async with self._client() as client:
                completion = await client.chat.completions.create(**kwargs)  # type: ignore[arg-type]
        except OpenAIError as exc:
            raise _map_openai_error(exc) from exc

        choice = completion.choices[0]
        usage = completion.usage
        return ChatCompletionResult(
            id=completion.id or f"chatcmpl-{uuid.uuid4().hex[:12]}",
            model=completion.model or model,
            content=choice.message.content or "",
            finish_reason=choice.finish_reason or "stop",
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0,
            total_tokens=usage.total_tokens if usage else 0,
        )

    async def stream_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        kwargs: dict[str, object] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "stream": True,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens

        try:
            async with self._client() as client:
                stream = await client.chat.completions.create(**kwargs)  # type: ignore[arg-type]
                async for chunk in stream:
                    if chunk.choices and chunk.choices[0].delta.content:
                        yield chunk.choices[0].delta.content
        except OpenAIError as exc:
            raise _map_openai_error(exc) from exc

    async def create_embeddings(
        self,
        *,
        model: str,
        inputs: list[str],
    ) -> EmbeddingResult:
        try:
            async with self._client() as client:
                response = await client.embeddings.create(model=model, input=inputs)
        except OpenAIError as exc:
            raise _map_openai_error(exc) from exc

        usage = response.usage
        return EmbeddingResult(
            model=response.model or model,
            embeddings=[item.embedding for item in response.data],
            prompt_tokens=usage.prompt_tokens if usage else 0,
            total_tokens=usage.total_tokens if usage else 0,
        )
