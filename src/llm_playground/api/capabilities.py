from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    """Normalized model capability and quality profile."""

    supports_chat: bool = True
    supports_embeddings: bool = False
    supports_vision: bool = False
    supports_tools: bool = True
    supports_json_schema: bool = True
    supports_streaming: bool = True
    reasoning: bool = False
    context_window: int = 128_000
    max_output_tokens: int = 16_384
    code_score: int = 70
    reasoning_score: int = 70

    def to_dict(self) -> dict[str, bool]:
        return {
            "chat": self.supports_chat,
            "embeddings": self.supports_embeddings,
            "vision": self.supports_vision,
            "tools": self.supports_tools,
            "json_schema": self.supports_json_schema,
            "streaming": self.supports_streaming,
            "reasoning": self.reasoning,
        }


_CAPABILITY_CATALOG: dict[str, ModelCapabilities] = {
    "gpt-4o-mini": ModelCapabilities(
        supports_vision=True,
        context_window=128_000,
        max_output_tokens=16_384,
        code_score=78,
        reasoning_score=74,
    ),
    "gpt-4o": ModelCapabilities(
        supports_vision=True,
        context_window=128_000,
        max_output_tokens=16_384,
        code_score=90,
        reasoning_score=88,
    ),
    "o1": ModelCapabilities(
        supports_vision=True,
        reasoning=True,
        context_window=200_000,
        max_output_tokens=100_000,
        code_score=94,
        reasoning_score=98,
    ),
    "o3": ModelCapabilities(
        supports_vision=True,
        reasoning=True,
        context_window=200_000,
        max_output_tokens=100_000,
        code_score=96,
        reasoning_score=99,
    ),
    "claude-3-5-haiku": ModelCapabilities(
        supports_vision=True,
        context_window=200_000,
        max_output_tokens=8_192,
        code_score=80,
        reasoning_score=76,
    ),
    "claude-sonnet-4": ModelCapabilities(
        supports_vision=True,
        reasoning=True,
        context_window=200_000,
        max_output_tokens=64_000,
        code_score=95,
        reasoning_score=92,
    ),
    "claude-opus-4": ModelCapabilities(
        supports_vision=True,
        reasoning=True,
        context_window=200_000,
        max_output_tokens=32_000,
        code_score=96,
        reasoning_score=98,
    ),
    "gemini-2.5-flash": ModelCapabilities(
        supports_vision=True,
        context_window=1_000_000,
        max_output_tokens=65_536,
        code_score=85,
        reasoning_score=84,
    ),
    "gemini-2.5-pro": ModelCapabilities(
        supports_vision=True,
        reasoning=True,
        context_window=1_000_000,
        max_output_tokens=65_536,
        code_score=93,
        reasoning_score=95,
    ),
    "deepseek-coder": ModelCapabilities(
        supports_vision=False,
        context_window=128_000,
        max_output_tokens=8_192,
        code_score=92,
        reasoning_score=84,
    ),
    "deepseek-r1": ModelCapabilities(
        supports_vision=False,
        reasoning=True,
        context_window=128_000,
        max_output_tokens=8_192,
        code_score=92,
        reasoning_score=95,
    ),
}


def get_model_capabilities(model_id: str) -> ModelCapabilities:
    """Resolve normalized capabilities for a model ID by exact/prefix match or heuristics."""
    lowered = model_id.lower()
    if lowered in _CAPABILITY_CATALOG:
        return _CAPABILITY_CATALOG[lowered]
    for prefix, caps in _CAPABILITY_CATALOG.items():
        if prefix in lowered:
            return caps
    if "embed" in lowered:
        return ModelCapabilities(
            supports_chat=False,
            supports_embeddings=True,
            supports_tools=False,
            supports_json_schema=False,
            supports_streaming=False,
            context_window=8_192,
            max_output_tokens=0,
            code_score=0,
            reasoning_score=0,
        )
    if any(h in lowered for h in ("opus", "o1", "o3", "r1")):
        return ModelCapabilities(reasoning=True, code_score=90, reasoning_score=95)
    if any(h in lowered for h in ("mini", "nano", "haiku", "flash-lite", "8b", "3b", "1b")):
        return ModelCapabilities(code_score=74, reasoning_score=70)
    return ModelCapabilities()
