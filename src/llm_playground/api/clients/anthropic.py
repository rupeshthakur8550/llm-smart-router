import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anthropic

from llm_playground.api.base import (
    BaseLLMProvider,
    ChatCompletionResult,
    DiscoveredModel,
    ProviderError,
)
from llm_playground.api.client_registry import client_identity, provider_client_registry
from llm_playground.helpers.egress import build_pinned_http_client, is_response_limit_error
from llm_playground.helpers.security import SecurityError


def _map_anthropic_error(exc: anthropic.APIError) -> ProviderError:
    if is_response_limit_error(exc):
        return ProviderError(
            "Upstream response violated size or encoding limits.",
            status_code=502,
            code="BAD_UPSTREAM_RESPONSE",
        )
    if isinstance(exc, anthropic.AuthenticationError):
        return ProviderError(str(exc), status_code=401, code="AUTHENTICATION_FAILED")
    if isinstance(exc, anthropic.PermissionDeniedError):
        return ProviderError(str(exc), status_code=403, code="ACCESS_DENIED")
    if isinstance(exc, anthropic.RateLimitError):
        return ProviderError(str(exc), status_code=429, code="RATE_LIMITED")
    return ProviderError(str(exc), status_code=502, code="PROVIDER_ERROR")


def _split_system_messages(
    messages: list[dict[str, str]],
) -> tuple[str | None, list[dict[str, str]]]:
    system_parts: list[str] = []
    chat_messages: list[dict[str, str]] = []
    for msg in messages:
        if msg.get("role") == "system":
            system_parts.append(msg.get("content", ""))
        else:
            chat_messages.append({"role": msg["role"], "content": msg.get("content", "")})
    return ("\n".join(system_parts) if system_parts else None), chat_messages


class AnthropicAdapter(BaseLLMProvider):
    """Native Anthropic Claude adapter using the official AsyncAnthropic SDK."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str | None = None,
        timeout: float = 15.0,
        allow_private: bool = True,
        client_scope: str = "ephemeral",
        connection_version: int = 0,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._timeout = timeout
        self._allow_private = allow_private
        self._client_scope = client_scope
        self._connection_version = connection_version

    def _new_client(self) -> anthropic.AsyncAnthropic:
        kwargs: dict[str, object] = {
            "api_key": self._api_key,
            "timeout": self._timeout,
            "max_retries": 0,
        }
        if self._base_url:
            kwargs["base_url"] = self._base_url.removesuffix("/v1")
        try:
            http_client = build_pinned_http_client(
                self._base_url, timeout=self._timeout, allow_private=self._allow_private
            )
        except SecurityError as exc:
            raise ProviderError(str(exc), status_code=502, code="UPSTREAM_UNAVAILABLE") from exc
        if http_client is not None:
            kwargs["http_client"] = http_client
        return anthropic.AsyncAnthropic(**kwargs)  # type: ignore[arg-type]

    @asynccontextmanager
    async def _client(self) -> AsyncIterator[anthropic.AsyncAnthropic]:
        key = client_identity(
            scope=self._client_scope,
            connection_version=self._connection_version,
            api_key=self._api_key,
            base_url=self._base_url or "https://api.anthropic.com",
            timeout=self._timeout,
            allow_private=self._allow_private,
        )
        async with provider_client_registry.lease(key, self._new_client) as client:
            yield client

    async def validate_connection(self) -> tuple[bool, str]:
        try:
            models = await self.list_models()
        except ProviderError as exc:
            return False, exc.message
        return True, f"Connected successfully ({len(models)} models discovered)."

    async def list_models(self) -> list[DiscoveredModel]:
        try:
            async with self._client() as client:
                page = await client.models.list()
        except anthropic.APIError as exc:
            raise _map_anthropic_error(exc) from exc

        return [
            DiscoveredModel(
                model_id=model.id,
                display_name=getattr(model, "display_name", model.id) or model.id,
                owned_by="anthropic",
                capabilities={"chat": True, "streaming": True},
            )
            for model in page.data
        ]

    async def verify_model(self, model_id: str) -> tuple[str, str | None]:
        try:
            async with self._client() as client:
                await client.messages.create(
                    model=model_id,
                    max_tokens=1,
                    messages=[{"role": "user", "content": "ping"}],
                )
            return "VERIFIED", None
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            return "ACCESS_DENIED", str(exc)
        except anthropic.RateLimitError as exc:
            return "RATE_LIMITED", str(exc)
        except anthropic.APIError as exc:
            return "UNAVAILABLE", str(exc)

    async def chat_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> ChatCompletionResult:
        system_prompt, chat_messages = _split_system_messages(messages)
        kwargs: dict[str, object] = {
            "model": model,
            "messages": chat_messages,
            "temperature": temperature,
            "max_tokens": max_tokens or 1024,
        }
        if system_prompt:
            kwargs["system"] = system_prompt

        try:
            async with self._client() as client:
                response = await client.messages.create(**kwargs)  # type: ignore[arg-type]
        except anthropic.APIError as exc:
            raise _map_anthropic_error(exc) from exc

        text_parts = [block.text for block in response.content if getattr(block, "text", None)]
        prompt_tokens = response.usage.input_tokens if response.usage else 0
        completion_tokens = response.usage.output_tokens if response.usage else 0
        return ChatCompletionResult(
            id=response.id or f"msg-{uuid.uuid4().hex[:12]}",
            model=response.model or model,
            content="".join(text_parts),
            finish_reason=response.stop_reason or "stop",
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        )

    async def stream_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        system_prompt, chat_messages = _split_system_messages(messages)
        kwargs: dict[str, object] = {
            "model": model,
            "messages": chat_messages,
            "temperature": temperature,
            "max_tokens": max_tokens or 1024,
        }
        if system_prompt:
            kwargs["system"] = system_prompt

        try:
            async with self._client() as client, client.messages.stream(**kwargs) as stream:  # type: ignore[arg-type]
                async for text in stream.text_stream:
                    yield text
        except anthropic.APIError as exc:
            raise _map_anthropic_error(exc) from exc
