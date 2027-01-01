from dataclasses import dataclass

PRICE_VERSION = "2026-12-v1"


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """Exact micro-USD pricing per 1,000,000 tokens."""

    input_micro_per_million: int
    output_micro_per_million: int


_MODEL_PRICING: dict[str, ModelPrice] = {
    "gpt-4o-mini": ModelPrice(input_micro_per_million=150_000, output_micro_per_million=600_000),
    "gpt-4o": ModelPrice(input_micro_per_million=2_500_000, output_micro_per_million=10_000_000),
    "claude-3-5-haiku": ModelPrice(
        input_micro_per_million=800_000, output_micro_per_million=4_000_000
    ),
    "claude-sonnet-4": ModelPrice(
        input_micro_per_million=3_000_000, output_micro_per_million=15_000_000
    ),
    "claude-opus-4": ModelPrice(
        input_micro_per_million=15_000_000, output_micro_per_million=75_000_000
    ),
    "text-embedding-3-small": ModelPrice(
        input_micro_per_million=20_000, output_micro_per_million=0
    ),
    "text-embedding-3-large": ModelPrice(
        input_micro_per_million=130_000, output_micro_per_million=0
    ),
}

_FALLBACK_PRICE = ModelPrice(input_micro_per_million=2_000_000, output_micro_per_million=2_000_000)


def has_known_pricing(model_id: str) -> bool:
    """Return True if the model has explicit or tier-hint pricing (not generic fallback)."""
    lowered = model_id.lower()
    if lowered in _MODEL_PRICING:
        return True
    if any(prefix in lowered for prefix in _MODEL_PRICING):
        return True
    return any(h in lowered for h in ("opus", "o1", "o3"))


def get_model_price(model_id: str) -> ModelPrice:
    """Look up pricing by exact match or prefix, falling back to conservative default."""
    lowered = model_id.lower()
    if lowered in _MODEL_PRICING:
        return _MODEL_PRICING[lowered]
    for prefix, price in _MODEL_PRICING.items():
        if prefix in lowered:
            return price
    if any(h in lowered for h in ("opus", "o1", "o3")):
        return ModelPrice(input_micro_per_million=15_000_000, output_micro_per_million=60_000_000)
    return _FALLBACK_PRICE


def calculate_cost_micro_usd(
    *,
    model_id: str,
    prompt_tokens: int,
    completion_tokens: int,
) -> int:
    """Calculate exact integer micro-USD cost from token counts."""
    price = get_model_price(model_id)
    input_cost = (prompt_tokens * price.input_micro_per_million) // 1_000_000
    output_cost = (completion_tokens * price.output_micro_per_million) // 1_000_000
    total = input_cost + output_cost
    if total == 0 and (prompt_tokens + completion_tokens) > 0:
        return max(1, (prompt_tokens + completion_tokens) * 2)
    return total
