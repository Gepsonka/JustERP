"""Without an owner URL the platform owner paths answer 503, never 500 (issue #328).

The Helm chart only passes ``DATABASE_URL`` to the api when
``database.ownerUrl`` is set; such a deployment must report the missing
capability clearly instead of failing on a connection. Needs no database.
"""

from __future__ import annotations

import pytest
from erp_api import frontend_modules
from erp_api.main import create_app
from erp_api.owner_db import OWNER_CONNECTION_FEATURE, owner_dsn
from erp_core import errors
from fastapi.testclient import TestClient


def test_owner_dsn_raises_feature_unavailable_without_a_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(errors.FeatureUnavailable) as caught:
        owner_dsn()

    assert caught.value.details["feature"] == OWNER_CONNECTION_FEATURE


def test_owner_dsn_returns_the_configured_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://owner@db/justerp")

    assert owner_dsn() == "postgresql://owner@db/justerp"


def test_frontend_bundle_without_owner_url_is_a_503_problem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(frontend_modules, "_bundle_index_cache", None)
    client = TestClient(create_app(), raise_server_exceptions=False)

    response = client.get("/api/v1/frontend-modules/smoke/1.0.0/index.js")

    assert response.status_code == 503
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["type"].endswith("feature_unavailable")
    assert body["details"]["feature"] == OWNER_CONNECTION_FEATURE
    assert "owner database connection" in body["detail"]
