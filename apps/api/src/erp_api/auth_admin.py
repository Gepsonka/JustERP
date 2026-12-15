"""Auth sidecar admin client (issues #215, #327).

The engine calls the BetterAuth sidecar (``apps/auth``) server to server
for invitation delivery, user provisioning, contact facts, recovery mail,
email and password changes, and revoking every session of a user. The
calls go to the sidecar's internal endpoints (``/internal/v1``), which are
never routed to browsers and authenticate with the shared
``AUTH_INTERNAL_SECRET`` (never sent to the browser, never logged).

Every method has an in-memory fake behind :func:`set_admin_client`, so
tests never touch the network or need real credentials;
:func:`get_admin_client` builds the httpx implementation from the process
environment (``AUTH_INTERNAL_URL`` / ``AUTH_INTERNAL_SECRET``). The internal
URL is the sidecar's separate internal listener, never the public one.

Delivery semantics: ``POST /internal/v1/invitations`` both provisions the
user and mails the set-password link, but answers 503 and creates nothing
without an SMTP relay (``ARCHITECTURE.md`` §9.12); the client then reports
``None`` so the caller provisions without email and tells the admin the
invite is pending but undelivered.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from http import HTTPStatus
from typing import Final, Protocol

import httpx
from erp_core import errors

__all__ = [
    "AuthAdminClient",
    "AuthConfig",
    "AuthUserExistsError",
    "AuthUserInfo",
    "HttpxAuthAdminClient",
    "get_admin_client",
    "set_admin_client",
]

logger = logging.getLogger(__name__)

#: How long the sidecar configuration is trusted (fail-closed invitation
#: gate, issue #215). A short TTL keeps a configuration change effective
#: within a minute without a lookup on every invitation call.
CONFIG_CACHE_TTL_SECONDS: Final = 60.0

#: Timeout for one admin call (mail delivery happens inside some of them).
REQUEST_TIMEOUT_SECONDS: Final = 15.0

#: Path prefix of the sidecar's engine-only endpoints.
INTERNAL_PREFIX: Final = "/internal/v1"


class AuthUserExistsError(ValueError):
    """The address is already an identity user (invite/create refused)."""


@dataclass(frozen=True, slots=True)
class AuthUserInfo:
    """Contact facts for one identity user (never secrets)."""

    id: str
    email: str | None
    last_sign_in_at: str | None = None
    created_at: str | None = None
    email_verified: bool = False


@dataclass(frozen=True, slots=True)
class AuthConfig:
    """The two sidecar settings the invitation gate reads.

    Invitations only proceed when public sign-up is disabled or new
    addresses cannot sign in without proving ownership (email
    verification required): otherwise a verified JWT email proves the
    token signature but not that the address belongs to the holder.
    """

    signup_enabled: bool = True
    email_verification_required: bool = False


class AuthAdminClient(Protocol):
    """Sidecar operations the users and platform APIs need (real or fake)."""

    async def invite_user(self, email: str) -> str | None:
        """Mail an invitation; return the new user id.

        Returns ``None`` when mail delivery is unavailable (the sidecar
        created nothing), so the caller can provision without email.
        Raises :class:`AuthUserExistsError` when the address is registered.
        """
        ...

    async def create_user(
        self, email: str, *, password: str | None = None, email_verified: bool = False
    ) -> str:
        """Provision a user without sending email; return its id."""
        ...

    async def auth_config(self) -> AuthConfig:
        """Read the sidecar configuration for the invitation gate."""
        ...

    async def get_user(self, user_id: str) -> AuthUserInfo:
        """Read one user's contact facts; raise 404 when unknown."""
        ...

    async def update_user(
        self, user_id: str, *, email: str | None = None, password: str | None = None
    ) -> AuthUserInfo:
        """Change a user's email (marked verified) and/or password."""
        ...

    async def delete_user(self, user_id: str) -> None:
        """Best-effort cleanup (tenant creation rollback); never raises."""
        ...

    async def send_recovery_email(self, user_id: str) -> None:
        """Mail the password-recovery link (force reset)."""
        ...

    async def revoke_sessions(self, user_id: str) -> int:
        """End every session of the user; return how many were revoked."""
        ...

    async def revoke_invitation(self, user_id: str) -> None:
        """Invalidate the user's unused set-password (invitation) link."""
        ...


def _payload(response: httpx.Response) -> dict[str, object]:
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _code(response: httpx.Response) -> str:
    code = _payload(response).get("code")
    return code if isinstance(code, str) else ""


def _user_info(payload: dict[str, object], fallback_id: str = "") -> AuthUserInfo:
    raw_id = payload.get("id")
    raw_email = payload.get("email")
    raw_last = payload.get("last_sign_in_at")
    raw_created = payload.get("created_at")
    return AuthUserInfo(
        id=raw_id if isinstance(raw_id, str) and raw_id else fallback_id,
        email=raw_email if isinstance(raw_email, str) else None,
        last_sign_in_at=raw_last if isinstance(raw_last, str) else None,
        created_at=raw_created if isinstance(raw_created, str) else None,
        email_verified=payload.get("email_verified") is True,
    )


class HttpxAuthAdminClient:
    """Live client over httpx (production; the fake covers tests)."""

    def __init__(self, base_url: str, internal_secret: str) -> None:
        self._base_url = base_url
        self._secret = internal_secret
        self._config_cache: tuple[float, AuthConfig] | None = None

    async def _request(
        self, method: str, path: str, payload: dict[str, object] | None = None
    ) -> httpx.Response:
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
                return await client.request(
                    method,
                    f"{self._base_url}{INTERNAL_PREFIX}{path}",
                    json=payload,
                    headers={"Authorization": f"Bearer {self._secret}"},
                )
        except httpx.HTTPError as exc:
            raise errors.IntegrationError(f"the auth sidecar is unreachable: {exc}") from exc

    @staticmethod
    def _raise_for(response: httpx.Response, action: str) -> None:
        if response.status_code == HTTPStatus.NOT_FOUND:
            raise errors.NotFound("Unknown user in this tenant")
        if response.status_code == HTTPStatus.CONFLICT:
            raise AuthUserExistsError(action)
        if response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY:
            detail = _payload(response).get("detail")
            raise errors.ValidationError(
                detail if isinstance(detail, str) else f"the auth sidecar rejected the {action}"
            )
        if response.status_code >= HTTPStatus.BAD_REQUEST:
            raise errors.IntegrationError(
                f"the auth sidecar rejected the {action} ({response.status_code} {_code(response)})"
            )

    def _created_id(self, response: httpx.Response) -> str:
        user_id = _payload(response).get("id")
        if not isinstance(user_id, str) or not user_id:
            raise errors.IntegrationError("the auth sidecar did not return a user id")
        return user_id

    async def invite_user(self, email: str) -> str | None:
        """Mail an invitation through the sidecar; ``None`` when mail is unavailable."""
        response = await self._request("POST", "/invitations", {"email": email})
        if response.status_code == HTTPStatus.SERVICE_UNAVAILABLE and _code(response) in (
            "mail_unavailable",
            "mail_failed",
        ):
            logger.warning("invitation email unavailable: %s", _code(response))
            return None
        self._raise_for(response, "invitation")
        return self._created_id(response)

    async def create_user(
        self, email: str, *, password: str | None = None, email_verified: bool = False
    ) -> str:
        """Provision a user (no mail); raise :class:`AuthUserExistsError` on a duplicate."""
        body: dict[str, object] = {"email": email, "email_verified": email_verified}
        if password is not None:
            body["password"] = password
        response = await self._request("POST", "/users", body)
        self._raise_for(response, "user")
        return self._created_id(response)

    async def auth_config(self) -> AuthConfig:
        """Read the sidecar configuration, cached for 60 s (fail closed).

        Any transport or shape problem raises :class:`IntegrationError` so
        callers refuse invitation work instead of trusting stale unknowns.
        """
        now = time.monotonic()
        cached = self._config_cache
        if cached is not None and now - cached[0] < CONFIG_CACHE_TTL_SECONDS:
            return cached[1]
        response = await self._request("GET", "/config")
        if response.status_code >= HTTPStatus.BAD_REQUEST:
            raise errors.IntegrationError(
                f"the auth configuration lookup failed ({response.status_code})"
            )
        payload = _payload(response)
        signup_enabled = payload.get("signup_enabled")
        verification_required = payload.get("email_verification_required")
        if not isinstance(signup_enabled, bool) or not isinstance(verification_required, bool):
            raise errors.IntegrationError("the auth configuration is missing the sign-up flags")
        config = AuthConfig(
            signup_enabled=signup_enabled, email_verification_required=verification_required
        )
        self._config_cache = (now, config)
        return config

    async def get_user(self, user_id: str) -> AuthUserInfo:
        """Read one user's contact facts; raise 404 when unknown."""
        response = await self._request("GET", f"/users/{user_id}")
        self._raise_for(response, "user lookup")
        return _user_info(_payload(response), user_id)

    async def update_user(
        self, user_id: str, *, email: str | None = None, password: str | None = None
    ) -> AuthUserInfo:
        """Change the email (marked verified) and/or the password."""
        body: dict[str, object] = {}
        if email is not None:
            body["email"] = email
        if password is not None:
            body["password"] = password
        response = await self._request("PATCH", f"/users/{user_id}", body)
        self._raise_for(response, "user update")
        return _user_info(_payload(response), user_id)

    async def delete_user(self, user_id: str) -> None:
        """Best-effort cleanup: log and swallow every failure."""
        try:
            response = await self._request("DELETE", f"/users/{user_id}")
        except errors.IntegrationError as exc:
            logger.warning("auth cleanup could not delete user: %s", exc)
            return
        if response.status_code >= HTTPStatus.BAD_REQUEST:
            logger.warning("auth cleanup could not delete user: %s", response.status_code)

    async def send_recovery_email(self, user_id: str) -> None:
        """Mail the recovery link; ``IntegrationError`` without an SMTP relay."""
        response = await self._request("POST", f"/users/{user_id}/recovery")
        if response.status_code == HTTPStatus.SERVICE_UNAVAILABLE:
            raise errors.IntegrationError(
                "Password recovery email is unavailable: no SMTP relay is configured"
            )
        self._raise_for(response, "recovery email")

    async def revoke_sessions(self, user_id: str) -> int:
        """End every session of the user; return how many were revoked."""
        response = await self._request("POST", f"/users/{user_id}/revoke-sessions")
        self._raise_for(response, "sign-out")
        revoked = _payload(response).get("revoked")
        return revoked if isinstance(revoked, int) else 0

    async def revoke_invitation(self, user_id: str) -> None:
        """Invalidate the user's unused set-password (invitation) link."""
        response = await self._request("DELETE", f"/users/{user_id}/invitation")
        if response.status_code == HTTPStatus.NOT_FOUND:
            # The identity user is already gone, and its link with it.
            return
        self._raise_for(response, "invitation revocation")


@dataclass(slots=True)
class _ClientSlot:
    """The process-wide client (a slot instead of a module global)."""

    client: AuthAdminClient | None = None


_slot = _ClientSlot()


def set_admin_client(client: AuthAdminClient | None) -> None:
    """Override the sidecar admin client (tests only)."""
    _slot.client = client


def get_admin_client() -> AuthAdminClient:
    """Return the process-wide client, building it from the environment once."""
    if _slot.client is None:
        url = os.environ.get("AUTH_INTERNAL_URL", "").rstrip("/")
        secret = os.environ.get("AUTH_INTERNAL_SECRET", "")
        if not url or not secret:
            raise errors.IntegrationError(
                "AUTH_INTERNAL_URL / AUTH_INTERNAL_SECRET are not configured"
            )
        _slot.client = HttpxAuthAdminClient(url, secret)
    return _slot.client
