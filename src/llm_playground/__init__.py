import uvicorn

from llm_playground.config import get_settings


def main() -> None:
    """Run the FastAPI application with Uvicorn."""
    settings = get_settings()
    uvicorn.run(
        "llm_playground.main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.environment == "development",
    )
