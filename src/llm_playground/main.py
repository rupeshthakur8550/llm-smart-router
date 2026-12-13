import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from llm_playground.config import get_settings
from llm_playground.dao.base import AuditEventRecord
from llm_playground.helpers.observability import configure_logging
from llm_playground.middleware.body_limit import BodySizeLimitMiddleware
from llm_playground.middleware.request_id import RequestContextMiddleware, get_current_request_id
from llm_playground.routers.audit import router as audit_router
from llm_playground.routers.completions import router as completions_router
from llm_playground.routers.connections import router as connections_router
from llm_playground.routers.deps import get_dao, get_observability, get_rate_limiter
from llm_playground.routers.keys import router as keys_router
from llm_playground.routers.models import router as models_router
from llm_playground.routers.providers import router as providers_router
from llm_playground.routers.tenants import router as tenants_router

settings = get_settings()
configure_logging(settings.log_level)
get_observability()

_SWEEP_INTERVAL_SECONDS = 60.0
_RESERVATION_RETENTION_SECONDS = 24 * 3600
_BUCKET_MAX_IDLE_SECONDS = 3600.0
_log = logging.getLogger(__name__)


def _sweep_once() -> None:
    """One housekeeping pass: free dead reservations and bound in-memory/table growth."""
    dao = get_dao()
    expired = dao.expire_stale_reservations()
    if expired:
        _log.warning("Expired %d stale budget reservations", expired)
    pruned = dao.prune_terminal_reservations(older_than_seconds=_RESERVATION_RETENTION_SECONDS)
    if pruned:
        _log.info("Pruned %d terminal reservation rows", pruned)
    limiter = get_rate_limiter()
    prune_idle = getattr(limiter, "prune_idle", None)
    if prune_idle is not None:  # in-memory limiter only; Redis keys expire on their own TTL
        dropped = prune_idle(max_idle_seconds=_BUCKET_MAX_IDLE_SECONDS)
        if dropped:
            _log.info("Dropped %d idle rate-limit buckets", dropped)


async def _sweep_stale_reservations() -> None:
    """Periodic housekeeping: reservation recovery/retention and rate-limiter memory bounds."""
    while True:
        try:
            await asyncio.to_thread(_sweep_once)
        except Exception:
            _log.exception("Housekeeping sweep failed")
        await asyncio.sleep(_SWEEP_INTERVAL_SECONDS)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    sweeper = asyncio.create_task(_sweep_stale_reservations())
    try:
        yield
    finally:
        sweeper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sweeper


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    lifespan=lifespan,
)

_MUTATING_METHODS = {"POST", "PATCH", "PUT", "DELETE"}


@app.exception_handler(StarletteHTTPException)
async def audit_denied_management_actions(
    request: Request, exc: StarletteHTTPException
) -> Response:
    """Record denied management-plane calls so boundary probing is not invisible (CWE-778).

    Logs permission denials (401/403) and denied mutations (404 hides existence on
    cross-tenant writes). Never logs the admin key. Audit failure must not mask the
    original response.
    """
    path = request.url.path
    is_mutation = request.method in _MUTATING_METHODS
    should_audit = path.startswith("/api/v1") and (
        exc.status_code in (401, 403) or (exc.status_code == 404 and is_mutation)
    )
    if should_audit:
        try:
            get_dao().record_audit_event(
                AuditEventRecord(
                    id=uuid4(),
                    tenant_id=request.headers.get("X-Tenant-ID", "unknown"),
                    actor_id=request.headers.get("X-Actor-ID", "unknown"),
                    action="management.access_denied",
                    resource_type=request.method,
                    resource_id=path,
                    before_state=None,
                    after_state={"status_code": exc.status_code},
                    request_id=get_current_request_id(),
                    created_at=datetime.now(UTC),
                )
            )
        except Exception:
            _log.exception("Failed to record denied-action audit event")
    return await http_exception_handler(request, exc)


app.add_middleware(BodySizeLimitMiddleware, max_body_bytes=2 * 1024 * 1024)
app.add_middleware(RequestContextMiddleware)

app.include_router(tenants_router)
app.include_router(providers_router)
app.include_router(connections_router)
app.include_router(models_router)
app.include_router(keys_router)
app.include_router(audit_router)
app.include_router(completions_router)


@app.get("/health", tags=["Health"])
async def health_check() -> dict[str, object]:
    """Health check endpoint with non-secret LLM configuration status."""
    # Do not disclose the configured provider base URL to unauthenticated callers (CWE-200).
    return {
        "status": "ok",
        "version": settings.app_version,
        "llm_configured": bool(settings.openai_api_key),
    }
