"""FastAPI dependencies: JWT identity plus per-request tenant transaction.

:func:`get_request_context` verifies the bearer token with :mod:`erp_core.auth`
and maps the token claims (``ARCHITECTURE.md`` §15.1) onto a frozen
context value. :func:`get_request_transaction` builds on it and opens one
tenant-scoped transaction per request (its connection carries the tenant,
§6.4) with the §15.1 membership check enforced.

**Service accounts** (ADR 0014) reach only the routes that say so: an endpoint
is closed to them until it is marked with :func:`allow_service_accounts`.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, replace
from typing import Annotated, Any, Final, Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from erp_core import errors
from erp_core.auth import JwtSettings, JwtVerifier, TokenVerificationError
from erp_core.db import (
    EngineTransaction,
    MembershipRevokedError,
    current_roles_for,
    engine_transaction_for,
    get_pool,
    require_open_membership,
)
from erp_core.service_accounts import AccountAccess, load_account_access
from erp_core.time_zones import person_time_zone, set_time_zone

__all__ = [
    "CurrentContext",
    "CurrentPerson",
    "RequestContext",
    "SignedInPerson",
    "TransactionContext",
    "allow_service_accounts",
    "configure_verifier",
    "get_request_context",
    "get_request_transaction",
    "get_signed_in_person",
    "get_verifier",
    "request_context_from_claims",
    "service_account_refused",
    "service_accounts_allowed",
    "verified_claims",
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

    ``roles`` are read from ``core.user_role`` on every request (issue #92):
    the JWT claim is only a hint, so role and Role Profile changes apply to the
    next request without waiting for a token refresh. ``platform_admin`` mirrors
    the ``platform_admin`` claim (``core.platform_admin``, §15.1) and grants
    access to platform endpoints only, never to tenant data.

    A service account has no roles. What it may do is in ``account``, read from
    the database on every request as well; the permission checks take it from
    there (:meth:`erp_core.permissions.PermissionStore.for_context`).
    """

    user_id: str
    tenant_id: str
    roles: tuple[str, ...] = ()
    platform_admin: bool = False
    principal_type: Literal["user", "service"] = "user"
    #: The scopes of a service account as text (``sales.SalesOrder:create``), to
    #: show them. Permission checks read ``account``.
    scopes: tuple[str, ...] = ()
    #: The secret a service token was made with; a revoked one ends the token.
    secret_id: str | None = None
    account: AccountAccess | None = None
    #: Verified ``exp`` claim as seconds since the epoch (``None`` when the
    #: issuer omits it). Long-lived streams (SSE, ``ARCHITECTURE.md``
    #: §17.3) close at ``exp`` so a revoked user stops receiving hints.
    exp: float | None = None


def request_context_from_claims(claims: Mapping[str, Any]) -> RequestContext:
    """Map verified JWT claims onto a :class:`RequestContext`.

    Raises :class:`TokenVerificationError` when the subject, tenant,
    principal-type, roles, or secret claim is missing or malformed. Whether
    the caller may still use the token is read from the database afterwards
    (:func:`get_request_context`).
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
    secret_id = claims.get("secret_id") if principal_type == "service" else None
    if principal_type == "service":
        if not isinstance(secret_id, str) or not secret_id:
            raise TokenVerificationError("service token names no secret")
        roles = ()  # A service account never has roles, whatever a token says.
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
        secret_id=secret_id,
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


#: Set on an endpoint by :func:`allow_service_accounts`.
_ALLOWED_MARK: Final = "__allows_service_accounts__"


def allow_service_accounts[Endpoint: Callable[..., Any]](endpoint: Endpoint) -> Endpoint:
    """Open a route to service accounts; put it under the route decorator.

    Only for an endpoint that takes the caller's rights from the engine
    (:meth:`erp_core.engine.EngineHandle.for_request`, ``require_permission``).
    One that asks for a role by name has no answer for an account.
    """
    setattr(endpoint, _ALLOWED_MARK, True)
    return endpoint


def service_accounts_allowed(endpoint: object) -> bool:
    """Whether a route's endpoint is open to service accounts."""
    return getattr(endpoint, _ALLOWED_MARK, False) is True


def service_account_refused() -> errors.PermissionDenied:
    """The 403 for a service account where only people are meant."""
    return errors.PermissionDenied(
        "Service accounts can't use this. It is meant for people.",
        code="service_account_refused",
    )


async def get_request_context(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> RequestContext:
    """FastAPI dependency: verify the bearer token, return the context.

    A service account gets no further than this on a route that is not marked
    with :func:`allow_service_accounts`, and nobody does in a suspended tenant
    (403 ``tenant_suspended``).
    """
    claims = await verified_claims(credentials)
    try:
        ctx = request_context_from_claims(claims)
        if ctx.principal_type == "user":
            return replace(ctx, roles=await _open_user_request(ctx.tenant_id, ctx.user_id))
        account = await _current_account(ctx)
    except TokenVerificationError as exc:
        logger.info("rejected bearer token: %s", exc)
        raise _unauthorized(INVALID_TOKEN_DETAIL) from exc
    except MembershipRevokedError as exc:
        logger.info("rejected deactivated membership: %s", exc)
        raise _unauthorized(INVALID_TOKEN_DETAIL) from exc
    texts = tuple(text for scope in account.scopes for text in scope.as_text())
    ctx = replace(ctx, account=account, scopes=texts)
    if not service_accounts_allowed(request.scope.get("endpoint")):
        raise service_account_refused()
    return ctx


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def verified_claims(credentials: HTTPAuthorizationCredentials | None) -> Mapping[str, Any]:
    """The claims of a verified bearer token; 401 without one.

    They say who the caller is, not what they may do: whether they may still
    work in the tenant the token names is not asked here.
    """
    token = "" if credentials is None else credentials.credentials.strip()
    if credentials is None or credentials.scheme.lower() != "bearer" or not token:
        raise _unauthorized("Missing bearer token")
    try:
        return await get_verifier().verify_token(token)
    except TokenVerificationError as exc:
        logger.info("rejected bearer token: %s", exc)
        raise _unauthorized(INVALID_TOKEN_DETAIL) from exc


@dataclass(frozen=True, slots=True)
class SignedInPerson:
    """Who a verified token belongs to, wherever they may work."""

    user_id: UUID
    #: The tenant the token names. The person may be shut out of it by now.
    tenant_id: str | None


async def get_signed_in_person(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> SignedInPerson:
    """FastAPI dependency for the way out of a tenant one can't work in any more.

    Only for listing one's own tenants and switching to another: it proves an
    identity and no membership. Service accounts are refused.
    """
    claims = await verified_claims(credentials)
    if claims.get("principal_type") == "service":
        raise service_account_refused()
    tenant_id = claims.get("tenant_id")
    try:
        user_id = UUID(str(claims.get("sub")))
    except ValueError as exc:
        raise _unauthorized(INVALID_TOKEN_DETAIL) from exc
    return SignedInPerson(user_id, tenant_id if isinstance(tenant_id, str) else None)


CurrentPerson = Annotated[SignedInPerson, Depends(get_signed_in_person)]


async def _current_account(ctx: RequestContext) -> AccountAccess:
    """The service account behind a verified token, as it is right now."""
    try:
        ids = UUID(ctx.tenant_id), UUID(ctx.user_id), UUID(str(ctx.secret_id))
    except ValueError as exc:
        raise MembershipRevokedError("unusable id in a service token") from exc
    pool = await get_pool()
    async with pool.acquire() as connection:
        account = await load_account_access(
            connection, tenant_id=ids[0], user_id=ids[1], secret_id=ids[2]
        )
        if account is not None:
            set_time_zone(await person_time_zone(connection, tenant_id=ids[0], user_id=ids[1]))
    if account is None:
        raise MembershipRevokedError("service account or secret is no longer valid")
    return account


CurrentContext = Annotated[RequestContext, Depends(get_request_context)]


async def _open_user_request(tenant_id: str, user_id: str) -> tuple[str, ...]:
    """A user's current role names from ``core.user_role``; sets their time zone.

    Runs on a pooled connection; all reads name the token's tenant and
    user explicitly, exactly like the request transaction will.
    """
    pool = await get_pool()
    connection = await pool.acquire()
    try:
        async with connection.transaction():
            try:
                roles = await current_roles_for(connection, tenant_id=tenant_id, user_id=user_id)
                await require_open_membership(
                    connection, tenant_id=UUID(tenant_id), user_id=UUID(user_id)
                )
                set_time_zone(
                    await person_time_zone(
                        connection, tenant_id=UUID(tenant_id), user_id=UUID(user_id)
                    )
                )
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
        raise _unauthorized(INVALID_TOKEN_DETAIL) from exc


#: The request transaction. ``scope="function"`` closes it (``COMMIT`` or
#: rollback) when the endpoint returns, before the response starts: with
#: FastAPI's default scope the client reads its ``201`` before the commit,
#: even when the commit then fails (issue #409). Always declare the
#: transaction through this alias: ``Depends(get_request_transaction)`` alone
#: brings the default scope back and opens a second transaction.
TransactionContext = Annotated[
    EngineTransaction, Depends(get_request_transaction, scope="function")
]
