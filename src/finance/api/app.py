"""FastAPI application factory (C7 backend)."""

from typing import Any

from fastapi import FastAPI, Response, status

from finance import __version__
from finance.core.config import get_config
from finance.store.health import check_database


def create_app() -> FastAPI:
    """Build the API app. Routes are added per milestone (LLD section 8)."""
    app = FastAPI(title="finance", version=__version__, docs_url=None, redoc_url=None)

    @app.get("/health")
    async def health(response: Response) -> dict[str, Any]:
        """Liveness plus database checks. Returns 503 when a dependency is down."""
        config = get_config()
        db = await check_database(
            config.database_url.get_secret_value(), config.db_connect_timeout_s
        )
        healthy = db.ok and db.age_version is not None
        if not healthy:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {
            "status": "ok" if healthy else "degraded",
            "version": __version__,
            "database": {
                "ok": db.ok,
                "server_version": db.server_version,
                "age_version": db.age_version,
                "error": db.error,
            },
        }

    return app
