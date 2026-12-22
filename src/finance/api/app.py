"""FastAPI application factory (C7 backend)."""

import re
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI, Request, Response, status

from finance import __version__
from finance.core.config import get_config
from finance.core.crypto import KeyMaterial
from finance.core.logging import configure_logging, correlation_id
from finance.store.health import check_database

_REQUEST_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")


def create_app() -> FastAPI:
    """Build the API app. Routes are added per milestone (LLD section 8)."""
    config = get_config()
    configure_logging(config.log_level, json_output=config.log_json)
    # Refuse to start with bad encryption keys, and in prod with missing ones.
    if config.app_env == "prod" or config.master_kek or config.blind_index_key:
        KeyMaterial.from_config(config)
    app = FastAPI(title="finance", version=__version__, docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def with_correlation_id(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Tag every log line of a request with one id; reuse a well-formed X-Request-ID."""
        incoming = request.headers.get("x-request-id", "")
        cid = incoming if _REQUEST_ID.match(incoming) else uuid.uuid4().hex
        token = correlation_id.set(cid)
        try:
            response = await call_next(request)
        finally:
            correlation_id.reset(token)
        response.headers["X-Request-ID"] = cid
        return response

    @app.get("/health")
    async def health(response: Response) -> dict[str, Any]:
        """Liveness plus database checks. Returns 503 when a dependency is down."""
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
