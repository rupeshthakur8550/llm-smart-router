import hashlib
import json
from dataclasses import asdict, dataclass
from uuid import UUID

from fastapi import HTTPException

from llm_playground.dao.base import VirtualKeyRecord


@dataclass(frozen=True, slots=True)
class PolicyScope:
    """Optional governance constraints at Platform, Tenant, or Project level."""

    allowed_models: tuple[str, ...] | None = None
    allowed_providers: tuple[str, ...] | None = None
    allowed_routing_profiles: tuple[str, ...] | None = None
    max_input_tokens: int | None = None
    max_output_tokens: int | None = None
    max_cost_micro_usd: int | None = None
    force_prompt_policy: str | None = None
    force_intelligence_policy: str | None = None
    allow_caching: bool = True


@dataclass(frozen=True, slots=True)
class EffectivePolicy:
    """Immutable effective policy computed from Platform ∩ Tenant ∩ Project ∩ Key ∩ Request."""

    tenant_id: str
    project_id: str
    virtual_key_id: UUID | None
    prompt_policy: str
    rewrite_enabled: bool
    routing_profile: str
    allowed_models: tuple[str, ...] | None
    allowed_providers: tuple[str, ...] | None
    max_input_tokens: int | None
    max_output_tokens: int | None
    max_cost_micro_usd: int | None
    allow_caching: bool
    intelligence_policy: str = "standard"
    compression_enabled: bool = False

    def fingerprint(self) -> str:
        """Invalidate cached decisions when any effective restriction changes."""
        payload = json.dumps(asdict(self), sort_keys=True, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _intersect(a: tuple[str, ...] | None, b: tuple[str, ...] | None) -> tuple[str, ...] | None:
    if a is None:
        return b
    if b is None:
        return a
    b_set = set(b)
    return tuple(item for item in a if item in b_set)


def _min_opt(a: int | None, b: int | None) -> int | None:
    if a is None:
        return b
    if b is None:
        return a
    return min(a, b)


def resolve_effective_policy(
    *,
    key_record: VirtualKeyRecord | None,
    requested_prompt_policy: str | None = None,
    requested_intelligence_policy: str | None = None,
    requested_routing_profile: str = "auto",
    platform_policy: PolicyScope | None = None,
    tenant_policy: PolicyScope | None = None,
    project_policy: PolicyScope | None = None,
) -> EffectivePolicy:
    """Intersect Platform ∩ Tenant ∩ Project ∩ Key ∩ Request; callers never weaken mandates."""
    tenant_id = key_record.tenant_id if key_record else "default"
    project_id = key_record.project_id if key_record else "default"

    scopes = [s for s in (platform_policy, tenant_policy, project_policy) if s is not None]
    allowed_models: tuple[str, ...] | None = (
        tuple(key_record.allowed_models) if key_record and key_record.allowed_models else None
    )
    allowed_providers: tuple[str, ...] | None = (
        tuple(key_record.allowed_providers) if key_record and key_record.allowed_providers else None
    )
    allowed_profiles: tuple[str, ...] | None = None
    max_in = key_record.max_input_tokens if key_record else None
    max_out = key_record.max_output_tokens if key_record else None
    max_cost = key_record.max_cost_micro_usd if key_record else None
    allow_caching = True
    forced_prompt: str | None = None
    forced_intel: str | None = None

    for scope in scopes:
        allowed_models = _intersect(allowed_models, scope.allowed_models)
        allowed_providers = _intersect(allowed_providers, scope.allowed_providers)
        allowed_profiles = _intersect(allowed_profiles, scope.allowed_routing_profiles)
        max_in = _min_opt(max_in, scope.max_input_tokens)
        max_out = _min_opt(max_out, scope.max_output_tokens)
        max_cost = _min_opt(max_cost, scope.max_cost_micro_usd)
        allow_caching = allow_caching and scope.allow_caching
        if (
            scope.force_prompt_policy
            and scope.force_prompt_policy != "raw"
            and (
                forced_prompt is None
                or (scope.force_prompt_policy == "role_concise" and forced_prompt == "concise")
            )
        ):
            forced_prompt = scope.force_prompt_policy
        if scope.force_intelligence_policy in ("off", "standard", "compress") and (
            forced_intel is None or scope.force_intelligence_policy == "off"
        ):
            forced_intel = scope.force_intelligence_policy

    if allowed_models == () or allowed_providers == () or allowed_profiles == ():
        raise HTTPException(status_code=403, detail="Effective policy denies this request.")

    key_policy = key_record.prompt_policy if key_record else "raw"
    mandated_prompt = forced_prompt or (key_policy if key_policy != "raw" else None)
    effective_prompt_policy = mandated_prompt or (requested_prompt_policy or "raw")

    if forced_intel is not None:
        effective_intel = forced_intel
    elif requested_intelligence_policy in ("off", "standard", "compress"):
        effective_intel = requested_intelligence_policy
    elif requested_routing_profile == "raw" and mandated_prompt is None:
        effective_intel = "off"
    else:
        effective_intel = "standard"

    if effective_intel == "off":
        rewrite_enabled = False
        compression_enabled = False
    elif effective_intel == "compress":
        rewrite_enabled = True
        compression_enabled = True
    else:
        rewrite_enabled = mandated_prompt is not None or (
            effective_prompt_policy != "raw" and requested_routing_profile != "raw"
        )
        compression_enabled = False

    effective_profile = requested_routing_profile
    if allowed_profiles is not None and effective_profile not in allowed_profiles:
        raise HTTPException(status_code=403, detail="Routing profile is not permitted.")

    return EffectivePolicy(
        tenant_id=tenant_id,
        project_id=project_id,
        virtual_key_id=key_record.id if key_record else None,
        prompt_policy=effective_prompt_policy,
        rewrite_enabled=rewrite_enabled,
        routing_profile=effective_profile,
        allowed_models=allowed_models,
        allowed_providers=allowed_providers,
        max_input_tokens=max_in,
        max_output_tokens=max_out,
        max_cost_micro_usd=max_cost,
        allow_caching=allow_caching,
        intelligence_policy=effective_intel,
        compression_enabled=compression_enabled,
    )
