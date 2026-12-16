"""Deadlocks and serialization failures answer a retryable 409 (issue #360)."""

from __future__ import annotations

import asyncpg
import httpx
import pytest
from erp_api.main import create_app


@pytest.mark.parametrize("error", [asyncpg.DeadlockDetectedError, asyncpg.SerializationError])
async def test_concurrency_failures_are_a_retryable_conflict(error: type[Exception]) -> None:
    app = create_app()

    @app.get("/__t360_conflict")
    async def conflict() -> None:
        raise error("lost the race")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/__t360_conflict")
    assert response.status_code == 409, response.text
    body = response.json()
    assert "conflict" in body["type"]
    assert body["details"] == {"retryable": True}
    assert "lost the race" not in response.text
