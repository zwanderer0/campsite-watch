"""HTTP caching contract for the single-page application shell."""
from __future__ import annotations

from fastapi.testclient import TestClient

from backend.app.main import create_app


def test_spa_index_is_never_served_from_stale_cache() -> None:
    response = TestClient(create_app()).get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    cache_control = response.headers["cache-control"].lower()
    assert "no-store" in cache_control
    assert "no-cache" in cache_control
    assert "must-revalidate" in cache_control
    assert response.headers["pragma"].lower() == "no-cache"
    assert response.headers["expires"] == "0"
