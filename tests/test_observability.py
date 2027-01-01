import json
import logging

from fastapi.testclient import TestClient

from llm_playground.config import Settings
from llm_playground.helpers.observability import ObservabilityManager, _JsonLogFormatter
from llm_playground.main import app


def test_http_response_includes_request_and_otel_trace_ids() -> None:
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.headers.get("X-Request-ID", "").startswith("req_")
    trace_id = resp.headers.get("X-Trace-ID", "")
    assert len(trace_id) == 32
    int(trace_id, 16)


def test_json_formatter_and_observability_manager_emit_structured_data() -> None:
    obs = ObservabilityManager(Settings(otel_service_name="llm-playground-test"))
    formatter = _JsonLogFormatter()

    with obs.start_span("test.span", attributes={"llm.model": "gpt-4o-mini"}):
        obs.record_llm_generation(
            tenant_id="default",
            project_id="default",
            user_id="alice",
            model="gpt-4o-mini",
            routed_task="trivial_chitchat",
            routed_role="general_assistant",
            cache_hit=False,
            prompt_tokens=5,
            completion_tokens=3,
            total_tokens=8,
            latency_ms=12.5,
        )
        record = logging.LogRecord(
            name="llm_playground.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="hello",
            args=(),
            exc_info=None,
        )
        record.extra_fields = {"event": "unit.test", "ok": True}  # type: ignore[attr-defined]
        formatted = json.loads(formatter.format(record))

    assert formatted["level"] == "INFO"
    assert formatted["event"] == "unit.test"
    assert formatted["ok"] is True
    assert len(formatted["trace_id"]) == 32


def test_low_cardinality_pool_lock_queue_metrics_and_sanitization() -> None:
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader

    from llm_playground.helpers.observability import _sanitize_metric_attrs

    sanitized = _sanitize_metric_attrs(
        {
            "endpoint": "chat.completions",
            "workload": "chat",
            "user_id": "sensitive-user-123",
            "tenant_id": "tenant-xyz",
            "request_id": "req_abc",
            "api_key": "sk-secret",
        }
    )
    assert sanitized == {"endpoint": "chat.completions", "workload": "chat"}

    reader = InMemoryMetricReader()
    obs = ObservabilityManager(
        Settings(otel_service_name="llm-playground-test"), metric_reader=reader
    )
    obs.record_queue_wait(workload="chat", duration_ms=4.2, outcome="admitted")
    obs.record_pool_checkout(backend="postgres", operation="reserve_budget", duration_ms=2.1)
    obs.record_lock_wait(lock_scope="concurrency", duration_ms=1.5, outcome="acquired")
    obs.record_llm_generation(
        tenant_id="tenant-secret",
        project_id="proj-secret",
        user_id="user-secret",
        model="gpt-4o-mini",
        routed_task="coding_debug",
        routed_role="senior_engineer",
        cache_hit=False,
        prompt_tokens=10,
        completion_tokens=5,
        total_tokens=15,
        latency_ms=25.0,
    )

    data = reader.get_metrics_data()
    assert data is not None
    names = {
        metric.name
        for rm in data.resource_metrics
        for sm in rm.scope_metrics
        for metric in sm.metrics
    }
    assert {
        "llm_gateway.requests",
        "llm_gateway.request.duration_ms",
        "llm_gateway.queue.wait_ms",
        "llm_gateway.db.pool.checkout_ms",
        "llm_gateway.lock.wait_ms",
    }.issubset(names)

    for rm in data.resource_metrics:
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                for dp in metric.data.data_points:
                    attrs = dict(dp.attributes or {})
                    assert "user_id" not in attrs
                    assert "tenant_id" not in attrs
                    assert "request_id" not in attrs


def test_telemetry_failure_isolation_never_breaks_request() -> None:
    obs = ObservabilityManager(Settings(otel_service_name="llm-playground-test"))

    class _BrokenInstrument:
        def add(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            raise RuntimeError("exporter down")

        def record(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            raise RuntimeError("exporter down")

    class _BrokenTracer:
        def start_as_current_span(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            raise RuntimeError("tracer down")

    class _BrokenLangfuse:
        def create_event(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            raise RuntimeError("langfuse down")

    obs._tracer = _BrokenTracer()  # type: ignore[assignment]
    obs._req_counter = _BrokenInstrument()  # type: ignore[assignment]
    obs._req_duration_hist = _BrokenInstrument()  # type: ignore[assignment]
    obs._queue_wait_hist = _BrokenInstrument()  # type: ignore[assignment]
    obs._pool_checkout_hist = _BrokenInstrument()  # type: ignore[assignment]
    obs._lock_wait_hist = _BrokenInstrument()  # type: ignore[assignment]
    obs._langfuse = _BrokenLangfuse()

    with obs.start_span("broken.span", attributes={"llm.model": "gpt-4o-mini"}):
        obs.record_queue_wait(workload="chat", duration_ms=1.0)
        obs.record_pool_checkout(backend="sqlite", operation="reserve", duration_ms=1.0)
        obs.record_lock_wait(lock_scope="concurrency", duration_ms=1.0)
        obs.record_llm_generation(
            tenant_id="default",
            project_id="default",
            user_id="u1",
            model="gpt-4o-mini",
            routed_task="trivial_chitchat",
            routed_role="general_assistant",
            cache_hit=False,
            prompt_tokens=1,
            completion_tokens=1,
            total_tokens=2,
            latency_ms=3.0,
        )
