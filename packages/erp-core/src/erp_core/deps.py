"""FastAPI dependency that builds a :class:`RequestContext` from a JWT.

Verifies the bearer token with :mod:`erp_core.auth` and maps the Supabase
claims (``ARCHITECTURE.md`` §15.1) onto a frozen context value. Opens no
database connections: the transaction context is set by a later ticket.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request, status

from erp_core.auth import JwtSettings, JwtVerifier, TokenVerificationError

__all__ = [
    "CurrentContext",
    "RequestContext",
    "configure_verifier",
    "get_request_context",
    "get_verifier",
    "request_context_from_claims",
    "service_principal_context",
]


@dataclass(frozen=True, slots=True)
class RequestContext:
    """Identity resolved from the request's bearer token.

    ``roles`` comes from the compact ``roles`` claim written by the Supabase
    Custom Access Token Hook; ``platform_admin`` mirrors the
    ``platform_admin`` claim (``core.platform_admin``, §15.1) and grants
    access to platform endpoints only, never to tenant data.
    """

    user_id: str
    tenant_id: str
    roles: tuple[str, ...] = ()
    platform_admin: bool = False


def service_principal_context(claims: Mapping[str, Any]) -> RequestContext:
    """Build a context for a service-principal token (workers, remote modules).

    Stub for ``ARCHITECTURE.md`` §15.1: the core does not issue scoped
    service tokens yet, so any token carrying the service marker is rejected
    until that ticket lands.
    """
    raise NotImplementedError(
        "service-principal tokens are not supported yet (ARCHITECTURE.md §15.1)"
    )


def request_context_from_claims(claims: Mapping[str, Any]) -> RequestContext:
    """Map verified JWT claims onto a :class:`RequestContext`.

    Raises :class:`TokenVerificationError` when the subject or tenant claim
    is missing or malformed. The "user is still a member of the tenant"
    check is intentionally left out: it needs ``core.user_role`` reads,
    which arrive with the transaction context in a later ticket.
    """
    if claims.get("token_type") == "service":
        return service_principal_context(claims)
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise TokenVerificationError("token is missing a subject claim")
    tenant_id = claims.get("tenant_id")
    if not isinstance(tenant_id, str) or not tenant_id:
        raise TokenVerificationError("token is missing a valid tenant claim")
    roles_claim = claims.get("roles", ())
    if roles_claim is None:
        roles: tuple[str, ...] = ()
    elif isinstance(roles_claim, (list, tuple)) and all(
        isinstance(role, str) for role in roles_claim
    ):
        roles = tuple(roles_claim)
    else:
        raise TokenVerificationError("token has an invalid roles claim")
    # ``is True`` on purpose: only a real JSON boolean grants the flag,
    # never a truthy string like "true".
    platform_admin = claims.get("platform_admin") is True
    return RequestContext(
        user_id=subject,
        tenant_id=tenant_id,
        roles=roles,
        platform_admin=platform_admin,
    )


_verifier: JwtVerifier | None = None


def configure_verifier(verifier: JwtVerifier | None) -> None:
    """Override the process-wide verifier (tests, app lifespan)."""
    global _verifier
    _verifier = verifier


def get_verifier() -> JwtVerifier:
    """Return the process-wide verifier, building it from env settings once."""
    global _verifier
    if _verifier is None:
        _verifier = JwtVerifier(JwtSettings())
    return _verifier


async def get_request_context(request: Request) -> RequestContext:
    """FastAPI dependency: verify the bearer token, return the context."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        claims = await get_verifier().verify_token(token.strip())
        return request_context_from_claims(claims)
    except TokenVerificationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


CurrentContext = Annotated[RequestContext, Depends(get_request_context)]
