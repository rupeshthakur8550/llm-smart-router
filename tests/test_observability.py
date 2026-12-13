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
