import math
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from enum import StrEnum

MAX_UPSTREAM_RESPONSE_BYTES = 4 * 1024 * 1024  # 4 MiB
MAX_SSE_EVENT_BYTES = 256 * 1024  # 256 KiB
MAX_STREAM_BUFFER_BYTES = 512 * 1024  # 512 KiB


class UsageSource(StrEnum):
    """Provenance of token usage accounting."""

    PROVIDER_REPORTED = "provider_reported"
    TOKENIZER_ESTIMATED = "tokenizer_estimated"
    CONSERVATIVE_RESERVED = "conservative_reserved"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class NormalizedUsage:
    """Immutable normalized usage record across sync and streaming inference."""

    input_tokens: int | None
    output_tokens: int | None
    reasoning_tokens: int | None = None
    cached_input_tokens: int | None = None
    total_tokens: int | None = None
    source: UsageSource = UsageSource.PROVIDER_REPORTED
    is_final: bool = True


class BillingOutcome(StrEnum):
    """Normalized billing certainty for upstream provider calls."""

    NOT_DISPATCHED = "not_dispatched"
    CONFIRMED_NOT_BILLED = "confirmed_not_billed"
    CONFIRMED_USAGE = "confirmed_usage"
    UNKNOWN = "unknown"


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
    "BAD_UPSTREAM_RESPONSE": "Upstream provider returned an invalid or oversized response.",
    "MISSING_CREDENTIALS": "A credential is required for this provider.",
    "MISSING_BASE_URL": "A base URL is required for this provider.",
}


class ProviderError(Exception):
    """Normalized provider exception with HTTP-friendly status category.

    `message` is the raw upstream detail (for server-side logs only). `safe_detail` is the
    generic, non-leaking text to return to inference-plane clients (CWE-209).
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 502,
        code: str = "PROVIDER_ERROR",
        billing_outcome: BillingOutcome | None = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.billing_outcome = (
            billing_outcome if billing_outcome is not None else BillingOutcome.UNKNOWN
        )

    @property
    def safe_detail(self) -> str:
        return _SAFE_PROVIDER_DETAIL.get(self.code, "Upstream provider error.")


def validate_chat_result(result: ChatCompletionResult) -> None:
    """Validate bounded size and non-negative token counts on upstream chat output."""
    if len(result.content.encode("utf-8")) > MAX_UPSTREAM_RESPONSE_BYTES:
        raise ProviderError(
            "Upstream chat response exceeded maximum allowed size.",
            status_code=502,
            code="BAD_UPSTREAM_RESPONSE",
        )
    if result.prompt_tokens < 0 or result.completion_tokens < 0 or result.total_tokens < 0:
        raise ProviderError(
            "Upstream chat response contained negative token counts.",
            status_code=502,
            code="BAD_UPSTREAM_RESPONSE",
        )


def validate_embedding_result(result: EmbeddingResult, *, expected_count: int) -> None:
    """Validate embedding count, consistent dimensions, finite floats, and token counts."""
    if len(result.embeddings) != expected_count:
        raise ProviderError(
            "Upstream embedding count did not match input count.",
            status_code=502,
            code="BAD_UPSTREAM_RESPONSE",
        )
    expected_dim: int | None = None
    total_elements = 0
    for vec in result.embeddings:
        if not vec or not all(math.isfinite(v) for v in vec):
            raise ProviderError(
                "Upstream embedding vector contained invalid or non-finite values.",
                status_code=502,
                code="BAD_UPSTREAM_RESPONSE",
            )
        if expected_dim is None:
            expected_dim = len(vec)
        elif len(vec) != expected_dim:
            raise ProviderError(
                "Upstream embedding batch had inconsistent vector dimensions.",
                status_code=502,
                code="BAD_UPSTREAM_RESPONSE",
            )
        total_elements += len(vec)
        if total_elements > 1_000_000:
            raise ProviderError(
                "Upstream embedding response exceeded maximum allowed vector elements.",
                status_code=502,
                code="BAD_UPSTREAM_RESPONSE",
            )
    if result.prompt_tokens < 0 or result.total_tokens < 0:
        raise ProviderError(
            "Upstream embedding response contained negative token counts.",
            status_code=502,
            code="BAD_UPSTREAM_RESPONSE",
        )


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
