"""The /health endpoint reports dependency status without leaking details."""

import pytest
from fastapi.testclient import TestClient

from finance.api import app as app_module
from finance.store.health import DbHealth


def _client(monkeypatch: pytest.MonkeyPatch, result: DbHealth) -> TestClient:
    async def fake_check(dsn: str, timeout_s: float) -> DbHealth:
        return result

    monkeypatch.setattr(app_module, "check_database", fake_check)
    return TestClient(app_module.create_app())


def test_health_ok_when_database_and_age_are_up(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(monkeypatch, DbHealth(ok=True, server_version="18.6", age_version="1.8.0"))
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_health_503_when_database_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    down = DbHealth(ok=False, server_version=None, age_version=None, error="OperationalError")
    response = _client(monkeypatch, down).get("/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["database"]["error"] == "OperationalError"


def test_health_503_when_age_extension_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    no_age = DbHealth(ok=True, server_version="18.6", age_version=None)
    assert _client(monkeypatch, no_age).get("/health").status_code == 503


def test_health_never_returns_the_connection_string(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:sekret@db:5432/finance")
    from finance.core.config import get_config

    get_config.cache_clear()
    client = _client(monkeypatch, DbHealth(ok=True, server_version="18.6", age_version="1.8.0"))
    assert "sekret" not in client.get("/health").text
    get_config.cache_clear()
