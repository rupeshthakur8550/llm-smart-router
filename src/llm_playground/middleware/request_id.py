import logging
import time
import uuid
from contextvars import ContextVar

from opentelemetry import trace
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

logger = logging.getLogger("llm_playground.http")
_tracer = trace.get_tracer("llm_playground.http")
_request_id_ctx: ContextVar[str] = ContextVar("request_id", default="")


def get_current_request_id() -> str:
    """Return the active request_id for the current async context."""
    return _request_id_ctx.get()


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attach X-Request-ID, OTel span/X-Trace-ID, and emit structured request timing."""

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        request_id = request.headers.get("X-Request-ID") or f"req_{uuid.uuid4().hex[:12]}"
        token = _request_id_ctx.set(request_id)
        start = time.perf_counter()
        with _tracer.start_as_current_span(f"{request.method} {request.url.path}") as span:
            span.set_attribute("http.method", request.method)
            span.set_attribute("http.target", request.url.path)
            span.set_attribute("gateway.request_id", request_id)
            try:
                response = await call_next(request)
                span.set_attribute("http.status_code", response.status_code)
            finally:
                _request_id_ctx.reset(token)

            duration_ms = (time.perf_counter() - start) * 1000.0
            response.headers["X-Request-ID"] = request_id
            ctx = span.get_span_context()
            if ctx and ctx.is_valid:
                response.headers["X-Trace-ID"] = format(ctx.trace_id, "032x")
            logger.info(
                "http.request",
                extra={
                    "extra_fields": {
                        "event": "http.request",
                        "method": request.method,
                        "path": request.url.path,
                        "status_code": response.status_code,
                        "duration_ms": round(duration_ms, 2),
                    }
                },
            )
            return response
