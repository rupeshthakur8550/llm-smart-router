import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from llm_playground.config import Settings
from llm_playground.middleware.request_id import get_current_request_id

logger = logging.getLogger("llm_playground.observability")


class _JsonLogFormatter(logging.Formatter):
    """Format logs as structured JSON with request_id and OpenTelemetry trace context."""

    def format(self, record: logging.LogRecord) -> str:
        span = trace.get_current_span()
        ctx = span.get_span_context() if span else None
        payload: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "request_id": get_current_request_id(),
            "message": record.getMessage(),
        }
        if ctx and ctx.is_valid:
            payload["trace_id"] = format(ctx.trace_id, "032x")
            payload["span_id"] = format(ctx.span_id, "016x")
        extra_fields = getattr(record, "extra_fields", None)
        if isinstance(extra_fields, dict):
            payload.update(extra_fields)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Configure structured JSON logging on the llm_playground logger hierarchy."""
    pkg_logger = logging.getLogger("llm_playground")
    pkg_logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not pkg_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(_JsonLogFormatter())
        pkg_logger.addHandler(handler)
    pkg_logger.propagate = False


class ObservabilityManager:
    """Unified OpenTelemetry (SigNoz/OTLP) + Langfuse + structured-log telemetry."""

    def __init__(self, settings: Settings) -> None:
        configure_logging(settings.log_level)
        self._settings = settings
        self._tracer = self._init_otel(settings)
        self._langfuse = self._init_langfuse(settings)

    @staticmethod
    def _init_otel(settings: Settings) -> trace.Tracer:
        resource = Resource.create({"service.name": settings.otel_service_name})
        provider = TracerProvider(resource=resource)
        if settings.otel_exporter_otlp_endpoint:
            exporter = OTLPSpanExporter(endpoint=settings.otel_exporter_otlp_endpoint)
            provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)
        return trace.get_tracer(settings.otel_service_name)

    @staticmethod
    def _init_langfuse(settings: Settings) -> object | None:
        if not (settings.langfuse_public_key and settings.langfuse_secret_key):
            return None
        try:
            from langfuse import Langfuse

            return Langfuse(
                public_key=settings.langfuse_public_key,
                secret_key=settings.langfuse_secret_key,
                host=settings.langfuse_host,
            )
        except Exception as exc:
            logger.warning("Failed to initialize Langfuse client: %s", exc)
            return None

    @contextmanager
    def start_span(
        self,
        name: str,
        *,
        attributes: dict[str, object] | None = None,
    ) -> Iterator[trace.Span]:
        """Start an OpenTelemetry span with safe primitive attributes."""
        with self._tracer.start_as_current_span(name) as span:
            if attributes:
                for key, val in attributes.items():
                    if isinstance(val, (str, bool, int, float)):
                        span.set_attribute(key, val)
            yield span

    def record_llm_generation(
        self,
        *,
        tenant_id: str,
        project_id: str,
        user_id: str,
        model: str,
        routed_task: str,
        routed_role: str,
        cache_hit: bool,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        latency_ms: float,
        status: str = "success",
    ) -> None:
        """Emit non-secret structured log, OTel span attributes, and optional Langfuse event."""
        fields: dict[str, object] = {
            "event": "llm.generation",
            "tenant_id": tenant_id,
            "project_id": project_id,
            "user_id": user_id,
            "model": model,
            "routed_task": routed_task,
            "routed_role": routed_role,
            "cache_hit": cache_hit,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "latency_ms": round(latency_ms, 2),
            "status": status,
        }
        span = trace.get_current_span()
        if span and span.is_recording():
            for key, val in fields.items():
                if isinstance(val, (str, bool, int, float)):
                    span.set_attribute(f"llm.{key}", val)

        logger.info("llm.generation", extra={"extra_fields": fields})

        if self._langfuse is not None:
            with suppress(Exception):
                self._langfuse.create_event(  # type: ignore[attr-defined]
                    name="llm.generation",
                    metadata=fields,
                )
