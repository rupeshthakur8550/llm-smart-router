import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException

from llm_playground.api.base import (
    MAX_SSE_EVENT_BYTES,
    MAX_STREAM_BUFFER_BYTES,
    BaseLLMProvider,
    BillingOutcome,
    ProviderError,
    validate_chat_result,
    validate_embedding_result,
)
from llm_playground.api.factory import create_provider_adapter
from llm_playground.api.registry import get_provider
from llm_playground.config import Settings
from llm_playground.dao.base import ConnectionDAO, ConnectionRecord
from llm_playground.helpers.circuit_breaker import ProviderCircuitBreaker
from llm_playground.helpers.pricing import PRICE_VERSION, get_model_price
from llm_playground.helpers.query_router import (
    RequestIntent,
    classify_query_intent,
    infer_model_tier,
    select_model_for_tier,
)
from llm_playground.helpers.response_cache import TTLCache
from llm_playground.helpers.security import SecurityError, assert_public_egress
from llm_playground.intelligence.bandit_router import ContextualBanditRouter
from llm_playground.intelligence.model_ranker import (
    RANKING_VERSION,
    ExecutionCandidate,
    RankedExecutionCandidate,
    pareto_frontier,
    rank_execution_candidates,
)
from llm_playground.intelligence.operational_scorer import OperationalTelemetryTracker
from llm_playground.intelligence.provider_ranker import (
    ConnectionCandidate,
    rank_provider_connections,
)
from llm_playground.intelligence.query_rewriter import REWRITE_VERSION
from llm_playground.intelligence.semantic_cache import SemanticResponseCache, SemanticScope
from llm_playground.intelligence.shadow_router import ShadowRouter
from llm_playground.schemas.completions import (
    ChatCompletionChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatResponseMessage,
    EmbeddingDataItem,
    EmbeddingRequest,
    EmbeddingResponse,
    UsageStats,
)
from llm_playground.services.connection_service import ConnectionService

_FORBIDDEN_PROVIDER = "Provider is not permitted for this key."
_ENV_PROVIDER = "openai"
_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DecisionContext:
    """Immutable request identity, governance, and intelligence version context."""

    execution_id: str
    tenant_id: str
    project_id: str
    virtual_key_id: str | None
    task_type: str
    tier: str
    role: str
    complexity: str
    routing_profile: str
    effective_policy_fingerprint: str
    ranking_version: str
    rewrite_version: str
    prompt_version: str
    pricing_version: str
    request_fingerprint: str
    deadline_at: datetime


@dataclass(frozen=True, slots=True)
class RouteExplanation:
    """Non-secret routing explainability summary for headers and telemetry."""

    selected_model: str
    provider_code: str
    source: str
    routing_profile: str
    task: str
    tier: str
    role: str
    fallback_count: int
    final_score: float | None = None
    selection_reason: str = "explicit_or_default"
    score_breakdown: dict[str, float] | None = None


@dataclass(frozen=True, slots=True)
class RouteDecision:
    """Immutable route decision shared across policy, cache, execution, stream, and settlement."""

    model: str
    connection_id: UUID | None
    connection_version: int | None
    provider_code: str
    circuit_key: str
    task: str
    tier: str
    role: str
    source: str  # "saved_connection" | "env_bootstrap"
    fallbacks: tuple["RouteDecision", ...] = ()
    context: DecisionContext | None = None
    primary: RankedExecutionCandidate | None = None
    ranked_fallbacks: tuple[RankedExecutionCandidate, ...] = ()
    explanation: RouteExplanation | None = None
    created_at: datetime | None = None


def _upstream_http_error(exc: ProviderError) -> HTTPException:
    """Map an upstream error to a client-safe HTTPException, logging the raw detail (CWE-209)."""
    _log.warning("upstream provider error [%s %s]: %s", exc.status_code, exc.code, exc.message)
    return HTTPException(status_code=exc.status_code, detail=exc.safe_detail)


def _is_verification_fresh(
    *,
    access_status: str,
    last_tested_at: datetime | None,
    ttl_seconds: int,
    now: datetime,
) -> bool:
    if access_status != "VERIFIED":
        return False
    if ttl_seconds <= 0:
        return True
    if last_tested_at is None:
        return False
    tested = last_tested_at if last_tested_at.tzinfo else last_tested_at.replace(tzinfo=UTC)
    return (now - tested).total_seconds() <= ttl_seconds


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
        operational_tracker: OperationalTelemetryTracker | None = None,
        shadow_router: ShadowRouter | None = None,
        use_pareto: bool = False,
        semantic_cache: SemanticResponseCache | None = None,
        bandit_router: ContextualBanditRouter | None = None,
    ) -> None:
        self._store = dao
        self._connection_service = connection_service
        self._settings = settings
        self._cache = cache
        self._circuit_breaker = circuit_breaker or ProviderCircuitBreaker()
        self._operational_tracker = operational_tracker or OperationalTelemetryTracker()
        self._shadow_router = shadow_router
        self._use_pareto = use_pareto
        self._semantic_cache = semantic_cache or (
            SemanticResponseCache(similarity_threshold=settings.semantic_cache_threshold)
            if settings.semantic_cache_enabled
            else None
        )
        self._bandit_router = bandit_router or (
            ContextualBanditRouter(exploration_rate=settings.bandit_exploration_rate)
            if settings.bandit_exploration_rate > 0.0
            else None
        )

    def _select_connection(
        self,
        *,
        model: str,
        connection_id: UUID | None,
        tenant_id: str,
        project_id: str = "default",
        authorization_scope: str = "",
        allowed_providers: list[str] | None,
    ) -> ConnectionRecord | None:
        """Pick the saved connection serving `model`; None means the .env bootstrap provider.

        Single source of truth for policy checks and execution, so both always agree.
        """
        if connection_id is not None:
            record = self._store.get_connection(connection_id, tenant_id=tenant_id)
            if record is None:
                raise HTTPException(status_code=404, detail="Connection not found.")
            if allowed_providers and record.provider_code not in allowed_providers:
                raise HTTPException(status_code=403, detail=_FORBIDDEN_PROVIDER)
            return record

        matched = self._store.find_connection_for_model(
            model, tenant_id=tenant_id, allowed_providers=allowed_providers
        )
        if matched is not None:
            return matched

        if self._store.list_connections(tenant_id=tenant_id):
            # The model exists only on a provider this key may not use.
            if allowed_providers and self._store.find_connection_for_model(
                model, tenant_id=tenant_id
            ):
                raise HTTPException(status_code=403, detail=_FORBIDDEN_PROVIDER)
            raise HTTPException(
                status_code=404,
                detail=(
                    f"Model '{model}' is not available on any saved connection. "
                    "Sync the connection or pass connection_id explicitly."
                ),
            )

        if self._settings.environment == "production":
            raise HTTPException(status_code=503, detail="No eligible managed connection.")

        if allowed_providers and _ENV_PROVIDER not in allowed_providers:
            raise HTTPException(status_code=403, detail=_FORBIDDEN_PROVIDER)
        return None

    def _require_eligible_saved_model(
        self,
        *,
        record: ConnectionRecord,
        model: str,
        capability: str,
        tenant_id: str,
        project_id: str = "default",
        allowed_models: list[str] | None = None,
        allowed_providers: list[str] | None = None,
        input_tokens: int = 0,
        max_output_tokens: int = 0,
    ) -> None:
        """Recheck mutable ownership, connection, model, and capability state."""
        tenant = self._store.get_tenant(tenant_id)
        project = self._store.get_project(project_id, tenant_id=tenant_id)
        if tenant is None or not tenant.is_active or project is None or not project.is_active:
            raise HTTPException(status_code=403, detail="Tenant or project is inactive.")
        if record.tenant_id != tenant_id or record.connection_status != "connected":
            raise HTTPException(status_code=503, detail="Connection is not eligible.")
        if allowed_models is not None and model not in allowed_models:
            raise HTTPException(status_code=403, detail="Model is not permitted.")
        if allowed_providers is not None and record.provider_code not in allowed_providers:
            raise HTTPException(status_code=403, detail=_FORBIDDEN_PROVIDER)
        model_record = self._store.get_model(record.id, model)
        if model_record is None or not model_record.is_enabled:
            raise HTTPException(status_code=503, detail="Model is not enabled.")
        if not _is_verification_fresh(
            access_status=model_record.access_status,
            last_tested_at=model_record.last_tested_at,
            ttl_seconds=self._settings.model_verification_ttl_seconds,
            now=datetime.now(UTC),
        ):
            raise HTTPException(status_code=503, detail="Model verification is stale or denied.")
        if not model_record.capabilities.get(capability, model_record.model_type == capability):
            raise HTTPException(status_code=422, detail="Model lacks the requested capability.")
        evidence = self._store.get_capability_verification(record.id, model, capability)
        if capability == "embeddings" and evidence is None:
            raise HTTPException(status_code=503, detail="Embedding capability is unverified.")
        if evidence is not None:
            expiry = evidence.expires_at
            if expiry is not None and expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=UTC)
            if (
                evidence.status != "VERIFIED"
                or evidence.connection_version != record.connection_version
                or (expiry is not None and expiry <= datetime.now(UTC))
            ):
                raise HTTPException(status_code=503, detail="Capability verification is stale.")
        if model_record.context_window is not None and (
            input_tokens + max_output_tokens > model_record.context_window
        ):
            raise HTTPException(status_code=422, detail="Model context limit exceeded.")

    def _resolve_target(
        self,
        *,
        model: str,
        connection_id: UUID | None,
        tenant_id: str,
        project_id: str = "default",
        authorization_scope: str = "",
        allowed_providers: list[str] | None,
    ) -> tuple[BaseLLMProvider, str, str]:
        """Return (adapter, provider_code, circuit_key). Sync: call via asyncio.to_thread."""
        record = self._select_connection(
            model=model,
            connection_id=connection_id,
            tenant_id=tenant_id,
            allowed_providers=allowed_providers,
        )
        if record is not None:
            adapter = self._connection_service.get_adapter_for_record(record)
            return adapter, record.provider_code, f"{tenant_id}:{record.id}"

        if not self._settings.openai_api_key:
            raise HTTPException(
                status_code=400,
                detail="No LLM connection or default API key is configured.",
            )
        spec = get_provider(_ENV_PROVIDER)
        if spec is None:
            raise HTTPException(status_code=500, detail="Default provider spec is missing.")
        try:
            assert_public_egress(
                self._settings.openai_base_url,
                allow_private=self._settings.allow_private_base_urls,
            )
        except SecurityError as exc:
            raise HTTPException(
                status_code=502, detail="Provider endpoint is not permitted."
            ) from exc
        adapter = create_provider_adapter(
            spec=spec,
            api_key=self._settings.openai_api_key,
            base_url=self._settings.openai_base_url,
            timeout=self._settings.request_timeout_seconds,
            allow_private_base_urls=self._settings.allow_private_base_urls,
            client_scope=f"env:{tenant_id}",
        )
        return adapter, _ENV_PROVIDER, f"{tenant_id}:env:{_ENV_PROVIDER}"

    def _adapter_for_decision(self, decision: RouteDecision, *, tenant_id: str) -> BaseLLMProvider:
        """Build an adapter directly from an immutable RouteDecision without re-selecting."""
        if decision.connection_id is not None:
            record = self._store.get_connection(decision.connection_id, tenant_id=tenant_id)
            if record is None:
                raise HTTPException(status_code=404, detail="Connection not found.")
            if record.connection_version != decision.connection_version:
                raise HTTPException(status_code=503, detail="Connection changed before dispatch.")
            ctx = decision.context
            allowed_models = None
            allowed_providers = None
            if ctx is not None and ctx.virtual_key_id is not None:
                key = self._store.get_virtual_key(UUID(ctx.virtual_key_id), tenant_id=tenant_id)
                if key is None or not key.is_active or key.revoked_at is not None:
                    raise HTTPException(status_code=401, detail="Virtual key is inactive.")
                allowed_models = key.allowed_models or None
                allowed_providers = key.allowed_providers or None
            self._require_eligible_saved_model(
                record=record,
                model=decision.model,
                capability="embeddings" if decision.task == "embeddings" else "chat",
                tenant_id=tenant_id,
                project_id=ctx.project_id if ctx is not None else "default",
                allowed_models=allowed_models,
                allowed_providers=allowed_providers,
            )
            return self._connection_service.get_adapter_for_record(record)
        if not self._settings.openai_api_key:
            raise HTTPException(
                status_code=400,
                detail="No LLM connection or default API key is configured.",
            )
        spec = get_provider(_ENV_PROVIDER)
        if spec is None:
            raise HTTPException(status_code=500, detail="Default provider spec is missing.")
        try:
            assert_public_egress(
                self._settings.openai_base_url,
                allow_private=self._settings.allow_private_base_urls,
            )
        except SecurityError as exc:
            raise HTTPException(
                status_code=502, detail="Provider endpoint is not permitted."
            ) from exc
        return create_provider_adapter(
            spec=spec,
            api_key=self._settings.openai_api_key,
            base_url=self._settings.openai_base_url,
            timeout=self._settings.request_timeout_seconds,
            allow_private_base_urls=self._settings.allow_private_base_urls,
            client_scope=f"env:{tenant_id}",
        )

    async def _guard_circuit(self, cb_key: str) -> int | None:
        allow_gen = getattr(self._circuit_breaker, "allow_request_with_generation", None)
        if allow_gen is not None:
            allowed, gen = await asyncio.to_thread(allow_gen, cb_key)
        else:
            allowed = await asyncio.to_thread(self._circuit_breaker.allow_request, cb_key)
            gen = None
        if not allowed:
            raise HTTPException(
                status_code=503,
                detail="Upstream provider circuit is OPEN due to recent failures.",
            )
        return gen

    async def _record_outcome(
        self,
        cb_key: str,
        exc: ProviderError | None,
        *,
        probe_gen: int | None = None,
        latency_ms: float = 0.0,
    ) -> None:
        if exc is None:
            self._operational_tracker.record_outcome(cb_key, latency_ms=latency_ms, success=True)
            if probe_gen is not None and probe_gen > 0:
                await asyncio.to_thread(
                    self._circuit_breaker.record_success,  # type: ignore[call-arg]
                    cb_key,
                    probe_gen=probe_gen,
                )
            else:
                await asyncio.to_thread(self._circuit_breaker.record_success, cb_key)
        else:
            self._operational_tracker.record_outcome(
                cb_key,
                latency_ms=latency_ms,
                success=False,
                timed_out=(exc.status_code == 504),
                client_validation_error=(exc.status_code in (400, 404, 422)),
            )
            if exc.status_code >= 500:
                if probe_gen is not None and probe_gen > 0:
                    await asyncio.to_thread(
                        self._circuit_breaker.record_failure,  # type: ignore[call-arg]
                        cb_key,
                        probe_gen=probe_gen,
                    )
                else:
                    await asyncio.to_thread(self._circuit_breaker.record_failure, cb_key)

    def resolve_route_decision(
        self,
        *,
        requested_model: str,
        messages: list[dict[str, str]],
        allowed_models: list[str] | None = None,
        allowed_providers: list[str] | None = None,
        tenant_id: str = "default",
        project_id: str = "default",
        virtual_key_id: str | None = None,
        execution_id: str | None = None,
        connection_id: UUID | None = None,
        intent: RequestIntent | None = None,
        routing_profile: str = "auto",
        input_tokens: int = 100,
        max_output_tokens: int = 512,
        effective_policy_fingerprint: str = "default",
        prompt_version: str = "raw",
    ) -> RouteDecision:
        """Resolve one immutable, versioned RouteDecision via combined model-connection ranking."""
        now = datetime.now(UTC)
        resolved_intent = intent or classify_query_intent(messages)
        exec_id = execution_id or f"exec_{uuid4().hex}"
        req_fp = hashlib.sha256(
            json.dumps(
                {
                    "requested_model": requested_model,
                    "messages": messages,
                    "routing_profile": routing_profile,
                    "connection_id": str(connection_id or ""),
                },
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        context = DecisionContext(
            execution_id=exec_id,
            tenant_id=tenant_id,
            project_id=project_id,
            virtual_key_id=virtual_key_id,
            task_type=resolved_intent.task,
            tier=resolved_intent.tier,
            role=resolved_intent.role,
            complexity="high" if resolved_intent.tier in ("code", "reasoning") else "standard",
            routing_profile=routing_profile,
            effective_policy_fingerprint=effective_policy_fingerprint,
            ranking_version=RANKING_VERSION,
            rewrite_version=REWRITE_VERSION,
            prompt_version=prompt_version,
            pricing_version=PRICE_VERSION,
            request_fingerprint=req_fp,
            deadline_at=now + timedelta(seconds=self._settings.request_timeout_seconds),
        )

        if requested_model != "auto":
            record = self._select_connection(
                model=requested_model,
                connection_id=connection_id,
                tenant_id=tenant_id,
                allowed_providers=allowed_providers,
            )
            if record is not None:
                self._require_eligible_saved_model(
                    record=record,
                    model=requested_model,
                    capability="chat",
                    tenant_id=tenant_id,
                    project_id=project_id,
                    allowed_models=allowed_models,
                    allowed_providers=allowed_providers,
                    input_tokens=input_tokens,
                    max_output_tokens=max_output_tokens,
                )
            if routing_profile == "private":
                p_code = record.provider_code if record is not None else _ENV_PROVIDER
                spec = get_provider(p_code)
                if spec is None or spec.category != "self_hosted":
                    raise HTTPException(
                        status_code=403,
                        detail="routing_profile='private' requires a self-hosted provider.",
                    )
            return self._build_decision(
                model=requested_model,
                record=record,
                tenant_id=tenant_id,
                task=resolved_intent.task,
                tier=infer_model_tier(requested_model),
                role=resolved_intent.role,
                context=context,
                created_at=now,
            )

        if connection_id is not None:
            connection = self._store.get_connection(connection_id, tenant_id=tenant_id)
            if connection is None:
                raise HTTPException(status_code=404, detail="Connection not found.")
            models = self._store.list_models(connection_id=connection_id)
        else:
            models = self._store.list_models(tenant_id=tenant_id)

        if models or connection_id is not None or self._store.list_connections(tenant_id=tenant_id):
            ttl_seconds = self._settings.model_verification_ttl_seconds
            exec_candidates: list[ExecutionCandidate] = []
            conn_cache: dict[UUID, ConnectionRecord] = {
                c.id: c for c in self._store.list_connections(tenant_id=tenant_id)
            }
            cap_map = self._store.list_capability_verifications(list(conn_cache.keys()), "chat")
            cb_state_cache: dict[str, str] = {}
            for m in models:
                if not (
                    m.is_enabled
                    and _is_verification_fresh(
                        access_status=m.access_status,
                        last_tested_at=m.last_tested_at,
                        ttl_seconds=ttl_seconds,
                        now=now,
                    )
                    and m.capabilities.get("chat", True)
                    and (allowed_models is None or m.model_id in allowed_models)
                    and (not allowed_providers or m.provider_code in allowed_providers)
                    and (
                        routing_profile != "private"
                        or (
                            (spec := get_provider(m.provider_code)) is not None
                            and spec.category == "self_hosted"
                        )
                    )
                ):
                    continue
                conn = conn_cache.get(m.connection_id)
                if conn is None:
                    continue
                try:
                    self._require_eligible_saved_model(
                        record=conn,
                        model=m.model_id,
                        capability="chat",
                        tenant_id=tenant_id,
                        project_id=project_id,
                        allowed_models=allowed_models,
                        allowed_providers=allowed_providers,
                        input_tokens=input_tokens,
                        max_output_tokens=max_output_tokens,
                    )
                except HTTPException:
                    continue
                cap = cap_map.get((m.connection_id, m.model_id))
                cap_version = "v1"
                verified_at = m.last_tested_at
                if cap is not None:
                    exp = (
                        cap.expires_at
                        if (cap.expires_at is None or cap.expires_at.tzinfo)
                        else cap.expires_at.replace(tzinfo=UTC)
                    )
                    if (
                        cap.status != "VERIFIED"
                        or cap.connection_version != conn.connection_version
                        or (exp is not None and exp <= now)
                    ):
                        continue
                    cap_version = cap.probe_version
                    verified_at = cap.verified_at or m.last_tested_at
                cb_key = f"{tenant_id}:{m.connection_id}"
                if cb_key not in cb_state_cache:
                    cb_state_cache[cb_key] = self._circuit_breaker.get_state(cb_key)
                exec_candidates.append(
                    ExecutionCandidate(
                        model_id=m.model_id,
                        connection_id=m.connection_id,
                        connection_version=conn.connection_version,
                        provider_code=m.provider_code,
                        connection_status=conn.connection_status,
                        access_status=m.access_status,
                        last_test_latency_ms=m.last_test_latency_ms,
                        verified_at=verified_at,
                        circuit_state=cb_state_cache[cb_key],
                        capability_version=cap_version,
                    )
                )

            bm_by_key: dict[tuple[str, str, str], object] = {}
            list_bm = getattr(self._store, "list_benchmark_results", None)
            if list_bm is not None and exec_candidates:
                bm_records = list_bm(
                    list({c.model_id for c in exec_candidates}),
                    resolved_intent.task,
                )
                for bm in bm_records:
                    if bm.status != "ACTIVE":
                        continue
                    exp_bm = (
                        bm.expires_at if bm.expires_at.tzinfo else bm.expires_at.replace(tzinfo=UTC)
                    )
                    if exp_bm <= now:
                        continue
                    bm_by_key[(bm.model_id, bm.connection_id, bm.model_version)] = bm

            enriched_candidates: list[ExecutionCandidate] = []
            for cand in exec_candidates:
                bm = bm_by_key.get(
                    (cand.model_id, str(cand.connection_id), cand.model_version)
                ) or bm_by_key.get((cand.model_id, "", cand.model_version))
                if bm is not None:
                    enriched_candidates.append(
                        ExecutionCandidate(
                            model_id=cand.model_id,
                            connection_id=cand.connection_id,
                            connection_version=cand.connection_version,
                            provider_code=cand.provider_code,
                            connection_status=cand.connection_status,
                            access_status=cand.access_status,
                            last_test_latency_ms=cand.last_test_latency_ms,
                            verified_at=cand.verified_at,
                            circuit_state=cand.circuit_state,
                            capability_version=cand.capability_version,
                            benchmark_quality_score=bm.quality_score,  # type: ignore[attr-defined]
                            benchmark_confidence_lb=bm.confidence_lower_bound,  # type: ignore[attr-defined]
                            benchmark_sample_count=bm.sample_count,  # type: ignore[attr-defined]
                            benchmark_latency_p95_ms=bm.latency_p95_ms,  # type: ignore[attr-defined]
                            benchmark_success_rate=bm.success_rate,  # type: ignore[attr-defined]
                            benchmark_is_fresh=True,
                        )
                    )
                else:
                    enriched_candidates.append(cand)

            if not enriched_candidates:
                raise HTTPException(
                    status_code=503,
                    detail="No verified chat model is available for this request.",
                )
            effective_tier = "reasoning" if routing_profile == "reasoning" else resolved_intent.tier
            ranked = rank_execution_candidates(
                task=resolved_intent.task,
                tier=effective_tier,
                candidates=enriched_candidates,
                input_tokens=input_tokens,
                max_output_tokens=max_output_tokens,
                routing_profile=routing_profile,
                ttl_seconds=ttl_seconds,
                now=now,
            )
            if not ranked:
                raise HTTPException(
                    status_code=503,
                    detail="No healthy chat model-connection candidate is available.",
                )
            if self._use_pareto:
                frontier = pareto_frontier(ranked)
                primary_cand = frontier[0] if frontier else ranked[0]
            else:
                primary_cand = (
                    self._bandit_router.select_candidate(
                        task=resolved_intent.task, candidates=ranked
                    )
                    if self._bandit_router is not None
                    else ranked[0]
                )
            if self._shadow_router is not None:
                self._shadow_router.evaluate_shadow(
                    task=resolved_intent.task,
                    tier=effective_tier,
                    candidates=enriched_candidates,
                    active_selected=primary_cand,
                    input_tokens=input_tokens,
                    max_output_tokens=max_output_tokens,
                    routing_profile=routing_profile,
                )
            record = conn_cache[primary_cand.connection_id]
            fallbacks: list[RouteDecision] = []
            ranked_fbs: list[RankedExecutionCandidate] = []
            primary_price = get_model_price(primary_cand.model_id)
            primary_blended = (
                primary_price.input_micro_per_million + primary_price.output_micro_per_million
            )
            for alt in ranked[1:]:
                alt_price = get_model_price(alt.model_id)
                alt_blended = alt_price.input_micro_per_million + alt_price.output_micro_per_million
                if alt_blended > primary_blended:
                    continue
                alt_rec = conn_cache[alt.connection_id]
                fallbacks.append(
                    self._build_decision(
                        model=alt.model_id,
                        record=alt_rec,
                        tenant_id=tenant_id,
                        task=resolved_intent.task,
                        tier=resolved_intent.tier,
                        role=resolved_intent.role,
                        context=context,
                        primary=alt,
                        created_at=now,
                    )
                )
                ranked_fbs.append(alt)
                break
            return self._build_decision(
                model=primary_cand.model_id,
                record=record,
                tenant_id=tenant_id,
                task=resolved_intent.task,
                tier=resolved_intent.tier,
                role=resolved_intent.role,
                fallbacks=tuple(fallbacks),
                context=context,
                primary=primary_cand,
                ranked_fallbacks=tuple(ranked_fbs),
                created_at=now,
            )
        else:
            if allowed_providers and _ENV_PROVIDER not in allowed_providers:
                raise HTTPException(status_code=403, detail=_FORBIDDEN_PROVIDER)
            model = (
                select_model_for_tier(
                    tier=resolved_intent.tier,
                    available_models=allowed_models,
                    default_model=self._settings.default_model,
                )
                if allowed_models
                else self._settings.default_model
            )
            record = None

        return self._build_decision(
            model=model,
            record=record,
            tenant_id=tenant_id,
            task=resolved_intent.task,
            tier=resolved_intent.tier,
            role=resolved_intent.role,
            context=context,
            created_at=now,
        )

    def resolve_embedding_decision(
        self,
        *,
        requested_model: str,
        allowed_providers: list[str] | None = None,
        tenant_id: str = "default",
        project_id: str = "default",
        virtual_key_id: str | None = None,
        allowed_models: list[str] | None = None,
        input_tokens: int = 0,
        connection_id: UUID | None = None,
    ) -> RouteDecision:
        """Resolve one immutable RouteDecision for embeddings."""
        record = self._select_connection(
            model=requested_model,
            connection_id=connection_id,
            tenant_id=tenant_id,
            allowed_providers=allowed_providers,
        )
        if record is not None:
            self._require_eligible_saved_model(
                record=record,
                model=requested_model,
                capability="embeddings",
                tenant_id=tenant_id,
                project_id=project_id,
                allowed_models=allowed_models,
                allowed_providers=allowed_providers,
                input_tokens=input_tokens,
            )
        return self._build_decision(
            model=requested_model,
            record=record,
            tenant_id=tenant_id,
            task="embeddings",
            tier="economy",
            role="general_assistant",
            context=DecisionContext(
                execution_id=f"exec_{uuid4().hex}",
                tenant_id=tenant_id,
                project_id=project_id,
                virtual_key_id=virtual_key_id,
                task_type="embeddings",
                tier="economy",
                role="general_assistant",
                complexity="standard",
                routing_profile="auto",
                effective_policy_fingerprint="",
                ranking_version=RANKING_VERSION,
                rewrite_version=REWRITE_VERSION,
                prompt_version="raw",
                pricing_version=PRICE_VERSION,
                request_fingerprint="",
                deadline_at=datetime.now(UTC)
                + timedelta(seconds=self._settings.request_timeout_seconds),
            ),
        )

    def _rank_connection_for_model(
        self,
        *,
        model_id: str,
        eligible_records: list,
        connection_id: UUID | None,
        tenant_id: str,
        project_id: str = "default",
        authorization_scope: str = "",
        allowed_providers: list[str] | None,
    ) -> ConnectionRecord | None:
        if connection_id is not None:
            return self._select_connection(
                model=model_id,
                connection_id=connection_id,
                tenant_id=tenant_id,
                allowed_providers=allowed_providers,
            )
        conn_candidates: list[ConnectionCandidate] = []
        conn_map: dict[UUID, ConnectionRecord] = {}
        for m in eligible_records:
            if m.model_id != model_id or m.connection_id in conn_map:
                continue
            rec = self._store.get_connection(m.connection_id, tenant_id=tenant_id)
            if rec is None:
                continue
            conn_map[rec.id] = rec
            conn_candidates.append(
                ConnectionCandidate(
                    connection_id=rec.id,
                    provider_code=rec.provider_code,
                    connection_status=rec.connection_status,
                    last_test_latency_ms=m.last_test_latency_ms,
                    circuit_state=self._circuit_breaker.get_state(f"{tenant_id}:{rec.id}"),
                )
            )
        if not conn_candidates:
            return self._select_connection(
                model=model_id,
                connection_id=None,
                tenant_id=tenant_id,
                allowed_providers=allowed_providers,
            )
        best = rank_provider_connections(conn_candidates)[0]
        return conn_map[best.connection_id]

    @staticmethod
    def _build_decision(
        *,
        model: str,
        record: ConnectionRecord | None,
        tenant_id: str,
        task: str,
        tier: str,
        role: str,
        fallbacks: tuple["RouteDecision", ...] = (),
        context: DecisionContext | None = None,
        primary: RankedExecutionCandidate | None = None,
        ranked_fallbacks: tuple[RankedExecutionCandidate, ...] = (),
        created_at: datetime | None = None,
    ) -> RouteDecision:
        source = "saved_connection" if record is not None else "env_bootstrap"
        provider_code = record.provider_code if record is not None else _ENV_PROVIDER
        routing_profile = context.routing_profile if context is not None else "auto"
        explanation = RouteExplanation(
            selected_model=model,
            provider_code=provider_code,
            source=source,
            routing_profile=routing_profile,
            task=task,
            tier=tier,
            role=role,
            fallback_count=len(fallbacks),
            final_score=round(primary.final_score, 4) if primary is not None else None,
            selection_reason=(
                primary.selection_reason
                if primary is not None
                else f"profile={routing_profile};source={source}"
            ),
            score_breakdown=(
                {
                    "quality": round(primary.quality_score, 4),
                    "cost": round(primary.cost_score, 4),
                    "latency": round(primary.latency_score, 4),
                    "reliability": round(primary.reliability_score, 4),
                    "capability": round(primary.capability_score, 4),
                }
                if primary is not None
                else None
            ),
        )
        if record is not None:
            return RouteDecision(
                model=model,
                connection_id=record.id,
                connection_version=record.connection_version,
                provider_code=record.provider_code,
                circuit_key=f"{tenant_id}:{record.id}",
                task=task,
                tier=tier,
                role=role,
                source="saved_connection",
                fallbacks=fallbacks,
                context=context,
                primary=primary,
                ranked_fallbacks=ranked_fallbacks,
                explanation=explanation,
                created_at=created_at,
            )
        return RouteDecision(
            model=model,
            connection_id=None,
            connection_version=None,
            provider_code=_ENV_PROVIDER,
            circuit_key=f"{tenant_id}:env:{_ENV_PROVIDER}",
            task=task,
            tier=tier,
            role=role,
            source="env_bootstrap",
            fallbacks=fallbacks,
            context=context,
            primary=primary,
            ranked_fallbacks=ranked_fallbacks,
            explanation=explanation,
            created_at=created_at,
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
        decision = self.resolve_route_decision(
            requested_model=requested_model,
            messages=messages,
            allowed_models=allowed_models,
            allowed_providers=allowed_providers,
            tenant_id=tenant_id,
            connection_id=connection_id,
            intent=intent,
        )
        return decision.model, decision.task, decision.tier

    def check_provider_policy(
        self,
        *,
        model: str,
        connection_id: UUID | None,
        tenant_id: str,
        project_id: str = "default",
        authorization_scope: str = "",
        allowed_providers: list[str] | None,
    ) -> None:
        """Reject forbidden, unknown, or cross-tenant targets before any reservation."""
        self._select_connection(
            model=model,
            connection_id=connection_id,
            tenant_id=tenant_id,
            allowed_providers=allowed_providers,
        )

    def lookup_cached_completion(
        self,
        payload: ChatCompletionRequest,
        *,
        target_model: str,
        tenant_id: str,
        project_id: str,
        messages: list[dict[str, str]],
        max_tokens: int | None,
        extra_cache_params: dict[str, object] | None = None,
        decision: RouteDecision | None = None,
        allow_caching: bool = True,
        authorization_scope: str = "",
    ) -> tuple[ChatCompletionResponse | None, str]:
        """Return (cached_response_or_None, cache_key) for an already-resolved route."""
        if (
            self._cache is None
            or not allow_caching
            or payload.cache_control == "no-store"
            or payload.stream
            or payload.temperature > 0.01
        ):
            return None, ""
        cache_key = self._cache_key_for_decision(
            payload=payload,
            target_model=target_model,
            tenant_id=tenant_id,
            project_id=project_id,
            messages=messages,
            max_tokens=max_tokens,
            extra_cache_params=extra_cache_params,
            decision=decision,
            authorization_scope=authorization_scope,
        )
        cached = self._cache.get(cache_key)
        if isinstance(cached, ChatCompletionResponse):
            return cached, cache_key
        if self._semantic_cache is not None and len(messages) == 1:
            q_text = messages[0].get("content", "")
            scope = SemanticScope(
                tenant_id=tenant_id,
                project_id=project_id,
                authorization_scope=authorization_scope,
                effective_policy_fingerprint=(
                    decision.context.effective_policy_fingerprint
                    if decision and decision.context
                    else ""
                ),
                model=target_model,
                routing_profile=payload.routing_profile,
            )
            sem_cached, _ = self._semantic_cache.lookup(scope=scope, query_text=q_text)
            if isinstance(sem_cached, ChatCompletionResponse):
                return sem_cached, cache_key
        return None, cache_key

    @staticmethod
    def _cache_key_for_decision(
        *,
        payload: ChatCompletionRequest,
        target_model: str,
        tenant_id: str,
        project_id: str,
        messages: list[dict[str, str]],
        max_tokens: int | None,
        extra_cache_params: dict[str, object] | None,
        decision: RouteDecision | None,
        authorization_scope: str = "",
    ) -> str:
        resolved_conn_id = decision.connection_id if decision is not None else payload.connection_id
        resolved_model = decision.model if decision is not None else target_model
        conn_ver = decision.primary.connection_version if (decision and decision.primary) else 1
        ctx = decision.context if decision is not None else None
        return TTLCache.make_key(
            tenant_id=tenant_id,
            project_id=project_id,
            authorization_scope=authorization_scope,
            policy_fingerprint=ctx.effective_policy_fingerprint if ctx else "",
            connection_id=str(resolved_conn_id or ""),
            connection_version=conn_ver,
            model=resolved_model,
            messages=messages,
            temperature=payload.temperature,
            max_tokens=max_tokens,
            prompt_version=ctx.prompt_version if ctx else "",
            rewrite_version=ctx.rewrite_version if ctx else "",
            extra_params=extra_cache_params,
        )

    async def execute_chat_completion(
        self,
        payload: ChatCompletionRequest,
        *,
        target_model: str,
        cache_key: str,
        tenant_id: str,
        project_id: str = "default",
        authorization_scope: str = "",
        allowed_providers: list[str] | None,
        messages: list[dict[str, str]],
        max_tokens: int | None,
        decision: RouteDecision | None = None,
        on_attempt_dispatch: Callable[[RouteDecision], None] | None = None,
        authorize_fallback: Callable[[RouteDecision], None] | None = None,
        on_attempt_failed: Callable[[RouteDecision, ProviderError], None] | None = None,
    ) -> tuple[ChatCompletionResponse, str]:
        """Execute upstream chat completion; returns (response, provider_code)."""
        used_attempt: RouteDecision | None = None
        if decision is not None:
            attempts = [decision, *decision.fallbacks]
            last_exc: ProviderError | None = None
            result = None
            used_provider = decision.provider_code
            for idx, attempt in enumerate(attempts):
                adapter = await asyncio.to_thread(
                    self._adapter_for_decision, attempt, tenant_id=tenant_id
                )
                cb_key = attempt.circuit_key
                try:
                    probe_gen = await self._guard_circuit(cb_key)
                except HTTPException:
                    if idx + 1 < len(attempts):
                        if on_attempt_failed is not None:
                            await asyncio.to_thread(
                                on_attempt_failed,
                                attempt,
                                ProviderError(
                                    "Circuit breaker open.",
                                    status_code=503,
                                    code="UPSTREAM_UNAVAILABLE",
                                    billing_outcome=BillingOutcome.NOT_DISPATCHED,
                                ),
                            )
                        continue
                    raise
                if idx > 0 and authorize_fallback is not None:
                    await asyncio.to_thread(authorize_fallback, attempt)
                if on_attempt_dispatch is not None:
                    await asyncio.to_thread(on_attempt_dispatch, attempt)
                try:
                    result = await adapter.chat_completion(
                        model=attempt.model,
                        messages=messages,
                        temperature=payload.temperature,
                        max_tokens=max_tokens,
                    )
                    validate_chat_result(result)
                    await self._record_outcome(cb_key, None, probe_gen=probe_gen)
                    used_provider = attempt.provider_code
                    used_attempt = attempt
                    break
                except ProviderError as exc:
                    await self._record_outcome(cb_key, exc, probe_gen=probe_gen)
                    last_exc = exc
                    retryable = exc.code in {
                        "UPSTREAM_UNAVAILABLE",
                        "UNAVAILABLE",
                        "RATE_LIMITED",
                    }
                    if retryable and idx + 1 < len(attempts):
                        if on_attempt_failed is not None:
                            await asyncio.to_thread(on_attempt_failed, attempt, exc)
                        continue
                    raise _upstream_http_error(exc) from exc
            if result is None:
                if last_exc is not None:
                    raise _upstream_http_error(last_exc) from last_exc
                raise HTTPException(
                    status_code=503, detail="Upstream provider is temporarily unavailable."
                )
            provider_code = used_provider
        else:
            adapter, provider_code, cb_key = await asyncio.to_thread(
                self._resolve_target,
                model=target_model,
                connection_id=payload.connection_id,
                tenant_id=tenant_id,
                allowed_providers=allowed_providers,
            )
            probe_gen = await self._guard_circuit(cb_key)
            try:
                result = await adapter.chat_completion(
                    model=target_model,
                    messages=messages,
                    temperature=payload.temperature,
                    max_tokens=max_tokens,
                )
                validate_chat_result(result)
            except ProviderError as exc:
                await self._record_outcome(cb_key, exc, probe_gen=probe_gen)
                raise _upstream_http_error(exc) from exc
            await self._record_outcome(cb_key, None, probe_gen=probe_gen)

        response = ChatCompletionResponse(
            id=result.id,
            model=result.model,
            choices=[
                ChatCompletionChoice(
                    index=0,
                    message=ChatResponseMessage(role="assistant", content=result.content),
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
            # Never store a fallback response under the primary model's cache key
            target_cache_key = cache_key
            if (
                used_attempt is not None
                and decision is not None
                and (
                    used_attempt.model != decision.model
                    or used_attempt.connection_id != decision.connection_id
                )
            ):
                target_cache_key = ""
            if target_cache_key:
                await asyncio.to_thread(self._cache.set, target_cache_key, response)
                if self._semantic_cache is not None and len(messages) == 1:
                    scope = SemanticScope(
                        tenant_id=tenant_id,
                        project_id=project_id,
                        authorization_scope=authorization_scope,
                        effective_policy_fingerprint=(
                            decision.context.effective_policy_fingerprint
                            if decision and decision.context
                            else ""
                        ),
                        model=response.model,
                        routing_profile=payload.routing_profile,
                    )
                    await asyncio.to_thread(
                        self._semantic_cache.store,
                        cache_key=target_cache_key,
                        scope=scope,
                        query_text=messages[0].get("content", ""),
                        response=response,
                    )
        return response, provider_code

    async def open_stream(
        self,
        payload: ChatCompletionRequest,
        *,
        target_model: str,
        tenant_id: str,
        project_id: str = "default",
        authorization_scope: str = "",
        allowed_providers: list[str] | None,
        messages: list[dict[str, str]],
        max_tokens: int | None,
        decision: RouteDecision | None = None,
    ) -> tuple[str, AsyncIterator[str]]:
        """Resolve the target up front (so errors are real HTTP statuses), then stream SSE.

        Returns (provider_code, event_iterator). The iterator raises ProviderError on
        upstream failure so the caller can emit an error event and mark the request failed.
        """
        if decision is not None:
            adapter = await asyncio.to_thread(
                self._adapter_for_decision, decision, tenant_id=tenant_id
            )
            provider_code = decision.provider_code
            cb_key = decision.circuit_key
            model_to_call = decision.model
        else:
            adapter, provider_code, cb_key = await asyncio.to_thread(
                self._resolve_target,
                model=target_model,
                connection_id=payload.connection_id,
                tenant_id=tenant_id,
                allowed_providers=allowed_providers,
            )
            model_to_call = target_model
        probe_gen = await self._guard_circuit(cb_key)

        async def _events() -> AsyncIterator[str]:
            buffered_bytes = 0
            try:
                async for delta in adapter.stream_completion(
                    model=model_to_call,
                    messages=messages,
                    temperature=payload.temperature,
                    max_tokens=max_tokens,
                ):
                    event = {
                        "object": "chat.completion.chunk",
                        "model": model_to_call,
                        "choices": [{"index": 0, "delta": {"content": delta}}],
                    }
                    line = f"data: {json.dumps(event)}\n\n"
                    line_bytes = len(line.encode("utf-8"))
                    buffered_bytes += line_bytes
                    if line_bytes > MAX_SSE_EVENT_BYTES or buffered_bytes > MAX_STREAM_BUFFER_BYTES:
                        raise ProviderError(
                            "Upstream stream exceeded bounded event or buffer limit.",
                            status_code=502,
                            code="BAD_UPSTREAM_RESPONSE",
                        )
                    yield line
            except ProviderError as exc:
                await self._record_outcome(cb_key, exc, probe_gen=probe_gen)
                _log.warning(
                    "upstream stream error [%s %s]: %s", exc.status_code, exc.code, exc.message
                )
                raise
            await self._record_outcome(cb_key, None, probe_gen=probe_gen)
            yield "data: [DONE]\n\n"

        return provider_code, _events()

    async def create_embeddings(
        self,
        payload: EmbeddingRequest,
        *,
        tenant_id: str,
        project_id: str = "default",
        authorization_scope: str = "",
        allowed_providers: list[str] | None,
        decision: RouteDecision | None = None,
    ) -> tuple[EmbeddingResponse, str]:
        """Create embeddings; returns (response, provider_code)."""
        if decision is not None:
            adapter = await asyncio.to_thread(
                self._adapter_for_decision, decision, tenant_id=tenant_id
            )
            provider_code = decision.provider_code
            cb_key = decision.circuit_key
            model_to_call = decision.model
        else:
            adapter, provider_code, cb_key = await asyncio.to_thread(
                self._resolve_target,
                model=payload.model,
                connection_id=payload.connection_id,
                tenant_id=tenant_id,
                allowed_providers=allowed_providers,
            )
            model_to_call = payload.model
        probe_gen = await self._guard_circuit(cb_key)
        inputs = [payload.input] if isinstance(payload.input, str) else payload.input
        try:
            result = await adapter.create_embeddings(model=model_to_call, inputs=inputs)
            validate_embedding_result(result, expected_count=len(inputs))
        except ProviderError as exc:
            await self._record_outcome(cb_key, exc, probe_gen=probe_gen)
            raise _upstream_http_error(exc) from exc
        await self._record_outcome(cb_key, None, probe_gen=probe_gen)

        response = EmbeddingResponse(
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
        return response, provider_code
