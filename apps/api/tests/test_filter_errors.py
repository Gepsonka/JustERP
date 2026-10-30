"""Filter errors surface as HTTP 400 through the API exception handlers."""

from __future__ import annotations

from erp_api.main import create_app
from erp_core.filters import compile_filter
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _app_with_unknown_field() -> FastAPI:
    app = create_app()

    @app.get("/_filter_probe")
    async def _probe() -> None:
        compile_filter({"field": "owner", "op": "=", "value": "x"}, fields={})

    return app


def test_unknown_filter_field_maps_to_400() -> None:
    response = TestClient(_app_with_unknown_field()).get("/_filter_probe")

    assert response.status_code == 400
    assert response.json()["type"] == "validation_error"
