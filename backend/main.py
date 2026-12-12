"""FastAPI entry point for the CloseLoop backend."""

from fastapi import FastAPI

from backend.config import settings

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="CloseLoop backend API.",
)


@app.get("/health")
def health() -> dict[str, str]:
    """Return service health status."""
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.app_version,
    }
