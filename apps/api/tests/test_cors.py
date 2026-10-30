"""Tests for the configurable CORS allowlist (issue #12)."""

from __future__ import annotations

from erp_api.main import create_app
from erp_api.settings import ApiSettings
from fastapi.testclient import TestClient


def test_no_cors_headers_by_default() -> None:
    client = TestClient(create_app(ApiSettings()))

    response = client.get("/health", headers={"Origin": "https://app.example.com"})

    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


def test_allowed_origin_gets_cors_headers() -> None:
    settings = ApiSettings.model_validate({"CORS_ALLOW_ORIGINS": "https://app.example.com"})
    client = TestClient(create_app(settings))

    response = client.get("/health", headers={"Origin": "https://app.example.com"})

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://app.example.com"


def test_unlisted_origin_gets_no_cors_headers() -> None:
    settings = ApiSettings.model_validate({"CORS_ALLOW_ORIGINS": "https://app.example.com"})
    client = TestClient(create_app(settings))

    response = client.get("/health", headers={"Origin": "https://other.example.com"})

    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


def test_blank_entries_are_ignored() -> None:
    settings = ApiSettings.model_validate({"CORS_ALLOW_ORIGINS": " , ,"})
    assert settings.cors_origins() == []

    client = TestClient(create_app(settings))
    response = client.get("/health", headers={"Origin": "https://app.example.com"})

    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers
