import json
from dataclasses import dataclass, field
from pathlib import Path

_PROVIDERS_JSON_PATH = Path(__file__).with_name("providers.json")


@dataclass(frozen=True, slots=True)
class ProviderSpec:
    """Master registry definition for a supported LLM provider."""

    provider_code: str
    name: str
    category: str  # "cloud" | "enterprise" | "self_hosted"
    adapter_type: str  # "openai_compatible" | "anthropic" | "gemini" | enterprise adapters
    default_base_url: str | None
    auth_type: str  # "bearer" | "x-api-key" | "api-key" | "aws_sigv4" | "gcp_oauth" | "none"
    discovery_strategy: str  # "automatic" | "native" | "provider_specific" | "manual"
    config_schema: dict[str, object] = field(default_factory=dict)
    default_models: tuple[str, ...] = ()
    is_active: bool = True


def _load_providers(path: Path = _PROVIDERS_JSON_PATH) -> tuple[ProviderSpec, ...]:
    raw_items: list[dict[str, object]] = json.loads(path.read_text(encoding="utf-8"))
    return tuple(
        ProviderSpec(
            provider_code=str(item["provider_code"]),
            name=str(item["name"]),
            category=str(item["category"]),
            adapter_type=str(item["adapter_type"]),
            default_base_url=(
                str(item["default_base_url"]) if item.get("default_base_url") is not None else None
            ),
            auth_type=str(item["auth_type"]),
            discovery_strategy=str(item["discovery_strategy"]),
            config_schema=dict(item.get("config_schema") or {}),  # type: ignore[arg-type]
            default_models=tuple(item.get("default_models") or ()),  # type: ignore[arg-type]
            is_active=bool(item.get("is_active", True)),
        )
        for item in raw_items
    )


PROVIDER_REGISTRY: tuple[ProviderSpec, ...] = _load_providers()
_PROVIDER_BY_CODE: dict[str, ProviderSpec] = {p.provider_code: p for p in PROVIDER_REGISTRY}


def list_providers(category: str | None = None) -> list[ProviderSpec]:
    """Return all active providers, optionally filtered by category."""
    items = [p for p in PROVIDER_REGISTRY if p.is_active]
    if category:
        return [p for p in items if p.category == category]
    return items


def get_provider(provider_code: str) -> ProviderSpec | None:
    """Look up a provider specification by its unique provider_code."""
    return _PROVIDER_BY_CODE.get(provider_code)
