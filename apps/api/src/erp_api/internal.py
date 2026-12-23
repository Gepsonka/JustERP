"""Engine-internal endpoints for the sign-in service (issue #362).

The BetterAuth sidecar no longer reads the main database, so it asks the
engine for the claims of every access token it mints:
``GET /internal/v1/token-claims/{user_id}`` answers
:func:`erp_core.kernel.claims.token_claims`.

Authenticated with the shared ``AUTH_INTERNAL_SECRET`` (bearer, compared in
constant time) and refused outright while it is unset. Server to server
only: left out of the OpenAPI document and never routed to browsers (the
web proxies forward ``/api`` and the sidecar's public prefix only).
"""

from __future__ import annotations

import hmac
import os
from typing import Annotated, Any
from uuid import UUID

from erp_core import db
from erp_core.kernel.claims import token_claims
from fastapi import APIRouter, Header, HTTPException, status

__all__ = ["INTERNAL_PREFIX", "internal_secret_matches", "router"]

#: Path prefix of the engine-internal endpoints.
INTERNAL_PREFIX = "/internal/v1"

router = APIRouter(prefix=INTERNAL_PREFIX, include_in_schema=False)


def internal_secret_matches(authorization: str | None) -> bool:
    """Whether ``authorization`` is ``Bearer <AUTH_INTERNAL_SECRET>`` (constant time).

    Always false while the secret is unset. The API's IP flood guard uses it
    to let the sign-in service through: it asks for claims on behalf of
    every user, from one address.
    """
    secret = os.environ.get("AUTH_INTERNAL_SECRET", "")
    scheme, _, token = (authorization or "").partition(" ")
    return (
        bool(secret)
        and scheme.lower() == "bearer"
        and hmac.compare_digest(token.strip().encode(), secret.encode())
    )


def _require_internal_secret(authorization: str | None) -> None:
    """Refuse a call without the sidecar's shared secret (503 while it is unset)."""
    if not os.environ.get("AUTH_INTERNAL_SECRET", ""):
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, detail="AUTH_INTERNAL_SECRET is not configured"
        )
    if not internal_secret_matches(authorization):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="missing or wrong internal secret")


@router.get("/token-claims/{user_id}")
async def read_token_claims(
    user_id: UUID, authorization: Annotated[str | None, Header()] = None
) -> dict[str, Any]:
    """The claims the sign-in service stamps into ``user_id``'s access token."""
    _require_internal_secret(authorization)
    pool = await db.get_pool()
    async with pool.acquire() as connection:
        return await token_claims(connection, user_id)
