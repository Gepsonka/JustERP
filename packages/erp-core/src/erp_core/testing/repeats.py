"""Check a route that declares ``erp_core.sdk.http.repeat_safe`` (issue #421)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from http import HTTPStatus
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import asyncpg
import httpx

if TYPE_CHECKING:
    from fastapi import FastAPI

__all__ = ["check_repeated_post"]


REPLAY = "Idempotent-Replay"


def _expect(response: httpx.Response, holds: object, before: str = "") -> None:
    if not holds:
        raise AssertionError(f"{before}{response.status_code} {response.text}")


async def check_repeated_post(
    app: FastAPI,
    path: str,
    content: Any,
    *,
    dsn: str,
    member: Mapping[str, Any],
    entities: Iterable[str],
) -> Any:
    """``POST`` twice with one key: one answer, for as long as its records may be read.

    ``entities`` are those of the records in the answer. One after the other is
    limited to another record for ``member``, the caller; meanwhile the repeated
    request must be a 404. Returns the answer.
    """
    headers = {"Idempotency-Key": uuid4().hex}
    transport = httpx.ASGITransport(app=app)
    owner = (UUID(str(member["tenant_id"])), UUID(str(member["user_id"])))
    admin = await asyncpg.connect(dsn)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:

            async def post() -> httpx.Response:
                return await client.post(path, json=content, headers=headers)

            first = await post()
            _expect(first, first.is_success and REPLAY not in first.headers)
            for entity in entities:
                await admin.execute(
                    "INSERT INTO core.user_permission (tenant_id, user_id, entity_key, value)"
                    " VALUES ($1, $2, $3, $4)",
                    *owner,
                    entity,
                    uuid4(),
                )
                try:
                    hidden = await post()
                finally:
                    await admin.execute(
                        "DELETE FROM core.user_permission WHERE tenant_id = $1 AND user_id = $2",
                        *owner,
                    )
                _expect(hidden, hidden.status_code == HTTPStatus.NOT_FOUND, f"{entity}: ")
            again = await post()
    finally:
        await admin.close()
    _expect(again, again.headers.get(REPLAY) == "true")
    _expect(again, again.status_code == first.status_code)
    _expect(again, again.json() == first.json(), f"not {first.text} but ")
    return first.json()
