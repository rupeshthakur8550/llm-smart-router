from fastapi import FastAPI

from llm_playground.config import get_settings
from llm_playground.helpers.observability import configure_logging
from llm_playground.middleware.body_limit import BodySizeLimitMiddleware
from llm_playground.middleware.request_id import RequestContextMiddleware
from llm_playground.routers.audit import router as audit_router
from llm_playground.routers.completions import router as completions_router
from llm_playground.routers.connections import router as connections_router
from llm_playground.routers.deps import get_observability
from llm_playground.routers.keys import router as keys_router
from llm_playground.routers.models import router as models_router
from llm_playground.routers.providers import router as providers_router
from llm_playground.routers.tenants import router as tenants_router

settings = get_settings()
configure_logging(settings.log_level)
get_observability()

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
)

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
    return {
        "status": "ok",
        "version": settings.app_version,
        "llm_configured": bool(settings.openai_api_key),
        "base_url": settings.openai_base_url,
    }
