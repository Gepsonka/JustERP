"""FastAPI dependencies: JWT identity plus per-request tenant transaction.

:func:`get_request_context` verifies the bearer token with :mod:`erp_core.auth`
and maps the token claims (``ARCHITECTURE.md`` §15.1) onto a frozen
context value. :func:`get_request_transaction` builds on it and opens one
tenant-scoped transaction per request (its connection carries the tenant,
§6.4) with the §15.1 membership check enforced.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, replace
from typing import Annotated, Any, Literal

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from erp_core.auth import JwtSettings, JwtVerifier, TokenVerificationError
from erp_core.db import (
    EngineTransaction,
    MembershipRevokedError,
    current_roles_for,
    engine_transaction_for,
    get_pool,
    is_member_active,
)

__all__ = [
    "CurrentContext",
    "RequestContext",
    "TransactionContext",
    "configure_verifier",
    "get_request_context",
    "get_request_transaction",
    "get_verifier",
    "request_context_from_claims",
]

logger = logging.getLogger(__name__)

#: Published as the OpenAPI security scheme so generated clients can
#: authenticate. ``auto_error=False`` keeps our own 401 responses.
bearer_scheme = HTTPBearer(auto_error=False)

#: Detail returned for every verification failure. The specific reason is
#: logged, never sent to the client.
INVALID_TOKEN_DETAIL = "Invalid or expired token"  # noqa: S105 not a secret: a constant label


@dataclass(frozen=True, slots=True)
class RequestContext:
    """Identity resolved from the request's bearer token.

    Service accounts are ordinary identity users (``ARCHITECTURE.md``
    §15.1): they verify exactly like people and differ only in the
    ``principal_type``/``scopes`` claims plus a valid ``tenant_id``.
    ``roles`` comes from the compact ``roles`` claim resolved by
    ``erp_core.kernel.claims`` for the auth sidecar; ``platform_admin`` mirrors the
    ``platform_admin`` claim (``core.platform_admin``, §15.1) and grants
    access to platform endpoints only, never to tenant data.

    For user principals ``roles`` is refreshed from ``core.user_role`` on
    every request (issue #92): the JWT claim is only a hint, so role and
    Role Profile changes apply to the next request without waiting for a
    token refresh. Service accounts keep the token hint: they hold no
    ``core.user_role`` rows and authorize from token claims + scopes.
    """

    user_id: str
    tenant_id: str
    roles: tuple[str, ...] = ()
    platform_admin: bool = False
    principal_type: Literal["user", "service"] = "user"
    scopes: tuple[str, ...] = ()
    #: Verified ``exp`` claim as seconds since the epoch (``None`` when the
    #: issuer omits it). Long-lived streams (SSE, ``ARCHITECTURE.md``
    #: §17.3) close at ``exp`` so a revoked user stops receiving hints.
    exp: float | None = None


def request_context_from_claims(claims: Mapping[str, Any]) -> RequestContext:
    """Map verified JWT claims onto a :class:`RequestContext`.

    Raises :class:`TokenVerificationError` when the subject, tenant,
    principal-type, roles, or scopes claim is missing or malformed. The
    "user is still a member of the tenant" check is intentionally left out:
    it needs ``core.user_role`` reads, which arrive with the transaction
    context in a later ticket.
    """
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise TokenVerificationError("token is missing a subject claim")
    tenant_id = claims.get("tenant_id")
    if not isinstance(tenant_id, str) or not tenant_id:
        raise TokenVerificationError("token is missing a valid tenant claim")
    principal_type_claim = claims.get("principal_type", "user")
    if principal_type_claim == "user":
        principal_type: Literal["user", "service"] = "user"
    elif principal_type_claim == "service":
        principal_type = "service"
    else:
        raise TokenVerificationError("token has an invalid principal_type claim")
    roles_claim = claims.get("roles", ())
    if roles_claim is None:
        roles: tuple[str, ...] = ()
    elif isinstance(roles_claim, (list, tuple)) and all(
        isinstance(role, str) for role in roles_claim
    ):
        roles = tuple(roles_claim)
    else:
        raise TokenVerificationError("token has an invalid roles claim")
    scopes_claim = claims.get("scopes", ())
    if scopes_claim is None:
        scopes: tuple[str, ...] = ()
    elif isinstance(scopes_claim, (list, tuple)) and all(
        isinstance(scope, str) for scope in scopes_claim
    ):
        scopes = tuple(scopes_claim)
    else:
        raise TokenVerificationError("token has an invalid scopes claim")
    # ``is True`` on purpose: only a real JSON boolean grants the flag,
    # never a truthy string like "true".
    platform_admin = claims.get("platform_admin") is True
    exp_claim = claims.get("exp")
    exp: float | None = (
        float(exp_claim)
        if isinstance(exp_claim, (int, float)) and not isinstance(exp_claim, bool)
        else None
    )
    return RequestContext(
        user_id=subject,
        tenant_id=tenant_id,
        roles=roles,
        platform_admin=platform_admin,
        principal_type=principal_type,
        scopes=scopes,
        exp=exp,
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


async def get_request_context(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> RequestContext:
    """FastAPI dependency: verify the bearer token, return the context."""
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials.strip()
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        claims = await get_verifier().verify_token(credentials.credentials.strip())
        ctx = request_context_from_claims(claims)
        if ctx.principal_type == "user":
            ctx = replace(ctx, roles=await _current_user_roles(ctx.tenant_id, ctx.user_id))
        return ctx
    except TokenVerificationError as exc:
        logger.info("rejected bearer token: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=INVALID_TOKEN_DETAIL,
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except MembershipRevokedError as exc:
        logger.info("rejected deactivated membership: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=INVALID_TOKEN_DETAIL,
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


CurrentContext = Annotated[RequestContext, Depends(get_request_context)]


async def _current_user_roles(tenant_id: str, user_id: str) -> tuple[str, ...]:
    """Resolve a user's current role names from ``core.user_role``.

    Runs on a pooled connection; both reads name the token's tenant and
    user explicitly, exactly like the request transaction will.
    """
    pool = await get_pool()
    connection = await pool.acquire()
    try:
        async with connection.transaction():
            try:
                roles = await current_roles_for(connection, tenant_id=tenant_id, user_id=user_id)
                if not await is_member_active(connection, tenant_id=tenant_id, user_id=user_id):
                    raise MembershipRevokedError("user is deactivated in this tenant")
                return roles
            except MembershipRevokedError:
                raise
            except ValueError:
                # Not parseable as UUIDs: no user_role row can match, and
                # the membership check rejects the token afterwards.
                return ()
    finally:
        await pool.release(connection)


async def get_request_transaction(
    ctx: Annotated[RequestContext, Depends(get_request_context)],
) -> AsyncIterator[EngineTransaction]:
    """FastAPI dependency: one tenant-scoped transaction per request (§11).

    Verifies the bearer token (via :func:`get_request_context`), then opens
    a transaction on the engine pool scoped to the token's tenant
    (§6.4, a :class:`~erp_core.data.TenantConnection`) with the §15.1
    membership check enforced. Commits on clean exit (running ``after_commit``
    callbacks); rolls back on any exception. Every endpoint that touches
    data depends on this (directly or via ``require_permission``) instead of
    :func:`get_request_context`, always as :data:`TransactionContext`, which
    commits before the response starts. A failed commit is therefore the
    request's error, and a streamed body cannot use the transaction.
    """
    try:
        async with engine_transaction_for(
            user_id=ctx.user_id,
            tenant_id=ctx.tenant_id,
            principal_type=ctx.principal_type,
        ) as tx:
            yield tx
    except MembershipRevokedError as exc:
        logger.info("rejected revoked membership: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=INVALID_TOKEN_DETAIL,
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


#: The request transaction. ``scope="function"`` closes it (``COMMIT`` or
#: rollback) when the endpoint returns, before the response starts: with
#: FastAPI's default scope the client reads its ``201`` before the commit,
#: even when the commit then fails (issue #409). Always declare the
#: transaction through this alias: ``Depends(get_request_transaction)`` alone
#: brings the default scope back and opens a second transaction.
TransactionContext = Annotated[
    EngineTransaction, Depends(get_request_transaction, scope="function")
]
