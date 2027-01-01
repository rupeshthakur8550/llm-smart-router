from llm_playground.api.base import BaseLLMProvider, ProviderError
from llm_playground.api.clients.anthropic import AnthropicAdapter
from llm_playground.api.clients.gemini import GeminiAdapter
from llm_playground.api.clients.openai_compatible import OpenAICompatibleAdapter
from llm_playground.api.registry import ProviderSpec


def create_provider_adapter(
    *,
    spec: ProviderSpec,
    api_key: str | None,
    base_url: str | None,
    timeout: float = 15.0,
    allow_private_base_urls: bool = True,
    client_scope: str = "ephemeral",
    connection_version: int = 0,
) -> BaseLLMProvider:
    """Instantiate the appropriate BaseLLMProvider adapter for a ProviderSpec.

    allow_private_base_urls=False (production) makes the adapter pin outbound calls to a
    vetted public IP and disable redirects (SSRF hardening).
    """
    resolved_url = base_url or spec.default_base_url

    if spec.adapter_type == "anthropic":
        if not api_key:
            raise ProviderError(
                "API key is required for Anthropic.",
                status_code=400,
                code="MISSING_CREDENTIALS",
            )
        return AnthropicAdapter(
            api_key=api_key,
            base_url=resolved_url,
            timeout=timeout,
            allow_private=allow_private_base_urls,
            client_scope=client_scope,
            connection_version=connection_version,
        )

    if spec.adapter_type == "gemini":
        if not resolved_url:
            raise ProviderError("Base URL is required.", status_code=400, code="MISSING_BASE_URL")
        return GeminiAdapter(
            spec=spec,
            api_key=api_key,
            base_url=resolved_url,
            timeout=timeout,
            allow_private=allow_private_base_urls,
            client_scope=client_scope,
            connection_version=connection_version,
        )

    if spec.adapter_type == "openai_compatible":
        if not resolved_url:
            raise ProviderError(
                f"Base URL is required for provider '{spec.provider_code}'.",
                status_code=400,
                code="MISSING_BASE_URL",
            )
        return OpenAICompatibleAdapter(
            spec=spec,
            api_key=api_key,
            base_url=resolved_url,
            timeout=timeout,
            allow_private=allow_private_base_urls,
            client_scope=client_scope,
            connection_version=connection_version,
        )

    raise ProviderError(
        f"Adapter '{spec.adapter_type}' for '{spec.provider_code}' is not yet enabled.",
        status_code=501,
        code="ADAPTER_NOT_IMPLEMENTED",
    )
