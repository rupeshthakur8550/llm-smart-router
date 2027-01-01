import json
import logging
import threading
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from llm_playground.config import Settings
from llm_playground.middleware.request_id import get_current_request_id

logger = logging.getLogger("llm_playground.observability")

_ALLOWED_METRIC_ATTRS: frozenset[str] = frozenset(
    {
        "endpoint",
        "workload",
        "provider",
        "outcome",
        "backend",
        "operation",
        "lock_scope",
        "cache_hit",
    }
)
_MAX_ATTR_LEN = 64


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


def _sanitize_metric_attrs(attrs: dict[str, object] | None) -> dict[str, str | bool]:
    """Keep only allowlisted, bounded low-cardinality attributes for metrics."""
    if not attrs:
        return {}
    clean: dict[str, str | bool] = {}
    for key, val in attrs.items():
        if key not in _ALLOWED_METRIC_ATTRS:
            continue
        if isinstance(val, bool):
            clean[key] = val
        elif isinstance(val, str):
            clean[key] = val[:_MAX_ATTR_LEN] or "unknown"
    return clean


class ObservabilityManager:
    """Unified OpenTelemetry (SigNoz/OTLP) + Langfuse + structured-log telemetry."""

    def __init__(
        self,
        settings: Settings,
        *,
        metric_reader: MetricReader | None = None,
    ) -> None:
        configure_logging(settings.log_level)
        self._settings = settings
        self._tracer = self._init_otel(settings)
        self._meter = self._init_metrics(settings, metric_reader=metric_reader)
        self._req_counter = self._meter.create_counter(
            "llm_gateway.requests",
            unit="1",
            description="Low-cardinality gateway inference requests",
        )
        self._req_duration_hist = self._meter.create_histogram(
            "llm_gateway.request.duration_ms",
            unit="ms",
            description="Gateway inference request duration in milliseconds",
        )
        self._queue_wait_hist = self._meter.create_histogram(
            "llm_gateway.queue.wait_ms",
            unit="ms",
            description="Admission scheduler queue wait time in milliseconds",
        )
        self._pool_checkout_hist = self._meter.create_histogram(
            "llm_gateway.db.pool.checkout_ms",
            unit="ms",
            description="Database pool checkout or reservation transaction time in milliseconds",
        )
        self._lock_wait_hist = self._meter.create_histogram(
            "llm_gateway.lock.wait_ms",
            unit="ms",
            description="Distributed concurrency/lock acquisition wait time in milliseconds",
        )
        self._langfuse = self._init_langfuse(settings)
        self._recent_traces: deque[dict[str, object]] = deque(maxlen=2000)
        self._traces_lock = threading.Lock()

    @property
    def langfuse_configured(self) -> bool:
        return self._langfuse is not None

    @property
    def langfuse_host(self) -> str:
        return self._settings.langfuse_host

    def get_recent_traces(
        self, *, tenant_id: str | None = None, limit: int = 200
    ) -> list[dict[str, object]]:
        """Return newest-first non-secret trace telemetry events for the admin dashboard."""
        capped = max(1, min(limit, 1000))
        with self._traces_lock:
            items = list(self._recent_traces)
        if tenant_id is not None:
            items = [item for item in items if item.get("tenant_id") == tenant_id]
        items.reverse()
        return items[:capped]

    @staticmethod
    def _init_otel(settings: Settings) -> trace.Tracer:
        try:
            resource = Resource.create({"service.name": settings.otel_service_name})
            provider = TracerProvider(resource=resource)
            if settings.otel_exporter_otlp_endpoint:
                exporter = OTLPSpanExporter(
                    endpoint=settings.otel_exporter_otlp_endpoint,
                    timeout=2.0,
                )
                provider.add_span_processor(
                    BatchSpanProcessor(
                        exporter,
                        max_queue_size=2048,
                        max_export_batch_size=512,
                        export_timeout_millis=2000,
                    )
                )
            trace.set_tracer_provider(provider)
            return trace.get_tracer(settings.otel_service_name)
        except Exception as exc:
            logger.warning("Failed to initialize OTel tracer: %s", exc)
            return trace.get_tracer(settings.otel_service_name)

    @staticmethod
    def _init_metrics(
        settings: Settings,
        *,
        metric_reader: MetricReader | None = None,
    ) -> metrics.Meter:
        try:
            resource = Resource.create({"service.name": settings.otel_service_name})
            readers: list[MetricReader] = []
            if metric_reader is not None:
                readers.append(metric_reader)
            elif settings.otel_exporter_otlp_endpoint:
                base = settings.otel_exporter_otlp_endpoint.rstrip("/")
                endpoint = base if base.endswith("/v1/metrics") else f"{base}/v1/metrics"
                exporter = OTLPMetricExporter(endpoint=endpoint, timeout=2.0)
                readers.append(
                    PeriodicExportingMetricReader(
                        exporter,
                        export_interval_millis=15000,
                        export_timeout_millis=2000,
                    )
                )
            provider = MeterProvider(resource=resource, metric_readers=readers)
            return provider.get_meter(settings.otel_service_name)
        except Exception as exc:
            logger.warning("Failed to initialize OTel meter: %s", exc)
            return metrics.get_meter(settings.otel_service_name)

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
        """Start an OpenTelemetry span with safe primitive attributes (failure-isolated)."""
        try:
            ctx_mgr = self._tracer.start_as_current_span(name)
            span = ctx_mgr.__enter__()
        except Exception:
            yield trace.INVALID_SPAN  # type: ignore[misc]
            return
        try:
            if attributes:
                for key, val in attributes.items():
                    if isinstance(val, (str, bool, int, float)):
                        with suppress(Exception):
                            span.set_attribute(key, val)
            yield span
        finally:
            with suppress(Exception):
                ctx_mgr.__exit__(None, None, None)

    def record_queue_wait(
        self, *, workload: str, duration_ms: float, outcome: str = "admitted"
    ) -> None:
        """Record admission scheduler queue wait time with low-cardinality attributes."""
        with suppress(Exception):
            attrs = _sanitize_metric_attrs({"workload": workload, "outcome": outcome})
            self._queue_wait_hist.record(max(0.0, float(duration_ms)), attributes=attrs)

    def record_pool_checkout(self, *, backend: str, operation: str, duration_ms: float) -> None:
        """Record DB pool checkout / reservation transaction latency."""
        with suppress(Exception):
            attrs = _sanitize_metric_attrs({"backend": backend, "operation": operation})
            self._pool_checkout_hist.record(max(0.0, float(duration_ms)), attributes=attrs)

    def record_lock_wait(
        self, *, lock_scope: str, duration_ms: float, outcome: str = "acquired"
    ) -> None:
        """Record distributed concurrency/lock wait time."""
        with suppress(Exception):
            attrs = _sanitize_metric_attrs({"lock_scope": lock_scope, "outcome": outcome})
            self._lock_wait_hist.record(max(0.0, float(duration_ms)), attributes=attrs)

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
        span_ctx = None
        with suppress(Exception):
            span = trace.get_current_span()
            if span:
                ctx = span.get_span_context()
                if ctx and ctx.is_valid:
                    span_ctx = ctx
                if span.is_recording():
                    for key, val in fields.items():
                        if isinstance(val, (str, bool, int, float)):
                            span.set_attribute(f"llm.{key}", val)

        req_id = get_current_request_id()
        trace_id_hex = format(span_ctx.trace_id, "032x") if span_ctx else req_id
        span_id_hex = format(span_ctx.span_id, "016x") if span_ctx else ""

        trace_entry: dict[str, object] = {
            **fields,
            "timestamp": datetime.now(UTC).isoformat(),
            "request_id": req_id,
            "trace_id": trace_id_hex,
            "span_id": span_id_hex,
            "langfuse_trace_id": trace_id_hex,
        }
        with self._traces_lock:
            self._recent_traces.append(trace_entry)

        with suppress(Exception):
            metric_attrs = _sanitize_metric_attrs(
                {
                    "endpoint": "chat.completions",
                    "workload": routed_task,
                    "cache_hit": cache_hit,
                    "outcome": status,
                }
            )
            self._req_counter.add(1, attributes=metric_attrs)
            self._req_duration_hist.record(max(0.0, float(latency_ms)), attributes=metric_attrs)

        with suppress(Exception):
            logger.info("llm.generation", extra={"extra_fields": fields})

        if self._langfuse is not None:
            with suppress(Exception):
                self._langfuse.create_event(  # type: ignore[attr-defined]
                    name="llm.generation",
                    trace_id=trace_id_hex or None,
                    metadata=fields,
                )
