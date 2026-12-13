from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field


@dataclass(slots=True)
class DiscoveredModel:
    """Normalized model metadata returned by a provider adapter."""

    model_id: str
    display_name: str
    owned_by: str | None = None
    model_type: str = "chat"
    context_window: int | None = None
    capabilities: dict[str, bool] = field(default_factory=dict)
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(slots=True)
class ChatCompletionResult:
    """Normalized non-streaming chat completion output."""

    id: str
    model: str
    content: str
    finish_reason: str = "stop"
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


@dataclass(slots=True)
class EmbeddingResult:
    """Normalized embedding output."""

    model: str
    embeddings: list[list[float]]
    prompt_tokens: int = 0
    total_tokens: int = 0


_SAFE_PROVIDER_DETAIL = {
    "AUTHENTICATION_FAILED": "Upstream provider rejected the gateway credentials.",
    "ACCESS_DENIED": "Upstream provider denied access to the requested model.",
    "RATE_LIMITED": "Upstream provider rate limit reached. Please retry later.",
    "UPSTREAM_UNAVAILABLE": "Upstream provider is temporarily unavailable.",
    "MISSING_CREDENTIALS": "A credential is required for this provider.",
    "MISSING_BASE_URL": "A base URL is required for this provider.",
}


class ProviderError(Exception):
    """Normalized provider exception with HTTP-friendly status category.

    `message` is the raw upstream detail (for server-side logs only). `safe_detail` is the
    generic, non-leaking text to return to inference-plane clients (CWE-209).
    """

    def __init__(self, message: str, *, status_code: int = 502, code: str = "PROVIDER_ERROR"):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code

    @property
    def safe_detail(self) -> str:
        return _SAFE_PROVIDER_DETAIL.get(self.code, "Upstream provider error.")


class BaseLLMProvider(ABC):
    """Common adapter interface for all LLM providers."""

    @abstractmethod
    async def validate_connection(self) -> tuple[bool, str]:
        """Validate credentials and connectivity. Returns (ok, message)."""

    @abstractmethod
    async def list_models(self) -> list[DiscoveredModel]:
        """Discover available models from the provider."""

    @abstractmethod
    async def verify_model(self, model_id: str) -> tuple[str, str | None]:
        """Execute a minimal inference probe. Returns (access_status, detail)."""

    @abstractmethod
    async def chat_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> ChatCompletionResult:
        """Execute a chat completion request."""

    @abstractmethod
    async def stream_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        """Yield incremental text chunks for streaming chat completions."""

    async def create_embeddings(
        self,
        *,
        model: str,
        inputs: list[str],
    ) -> EmbeddingResult:
        """Generate embeddings. Override in adapters that support embeddings."""
        raise ProviderError(
            "Embeddings are not supported by this provider adapter.",
            status_code=400,
            code="UNSUPPORTED_OPERATION",
        )
