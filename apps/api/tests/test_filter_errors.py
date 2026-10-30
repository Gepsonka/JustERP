"""Filter errors surface as HTTP 400 through the API exception handlers."""

from __future__ import annotations

from typing import Any

from erp_api.main import create_app
from erp_core.filters import compile_filter
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _app_for(filter_json: dict[str, Any]) -> FastAPI:
    app = create_app()

    @app.get("/_filter_probe")
    async def _probe() -> None:
        compile_filter(filter_json, fields={})

    return app


def test_unknown_filter_field_maps_to_400() -> None:
    response = TestClient(_app_for({"field": "owner", "op": "=", "value": "x"})).get(
        "/_filter_probe"
    )

    assert response.status_code == 400
    assert response.json()["type"] == "validation_error"


def test_over_limit_filter_maps_to_400() -> None:
    node: dict[str, Any] = {"field": "status", "op": "=", "value": "x"}
    for _ in range(5000):
        node = {"and": [node]}
    response = TestClient(_app_for(node)).get("/_filter_probe")

    assert response.status_code == 400
    assert response.json()["type"] == "validation_error"
