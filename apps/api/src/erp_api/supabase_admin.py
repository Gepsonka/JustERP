"""Supabase Auth Admin API client (issue #215).

The engine-held service key (never sent to the browser, never logged) calls
the Auth Admin API for invitation delivery, user lookups, recovery emails,
and account cleanup. Every method has an in-memory fake behind
:func:`set_admin_client`, so tests never touch the network or need real
credentials; :func:`get_admin_client` builds the httpx implementation from
the process environment (``SUPABASE_URL`` / ``SUPABASE_SERVICE_ROLE_KEY``).

Delivery semantics (verified against GoTrue v2.188.1 on the branch stack):
``POST /auth/v1/invite`` both provisions the user and sends the invite
email, but fails without a configured SMTP server; the client then falls
back to ``POST /auth/v1/admin/users`` (provision only, no email) and
reports ``email_sent=False`` so the API can tell the admin the invite is
pending but undelivered. GoTrue v2.188 exposes no admin endpoint for
listing or revoking one user's sessions, so session listing/revocation
lives in the privileged SQL helpers (migration 0041), not here.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Final, Protocol

import httpx
from erp_core import errors

__all__ = [
    "AuthAdminClient",
    "AuthSettings",
    "AuthUserExistsError",
    "AuthUserInfo",
    "get_admin_client",
    "set_admin_client",
]

logger = logging.getLogger(__name__)

#: How long the public Auth settings are trusted (fail-closed invitation
#: gate, issue #215). A short TTL keeps a settings change effective
#: within a minute without a settings fetch on every invitation call.
SETTINGS_CACHE_TTL_SECONDS: Final = 60.0


class AuthUserExistsError(ValueError):
    """The address is already a Supabase user (invite/create refused)."""


@dataclass(frozen=True, slots=True)
class AuthUserInfo:
    """Contact facts for one Supabase user (never secrets)."""

    id: str
    email: str | None
    last_sign_in_at: str | None = None
    created_at: str | None = None


@dataclass(frozen=True, slots=True)
class AuthSettings:
    """The two public GoTrue settings the invitation gate reads.

    Invitations only proceed when sign-up is disabled (``disable_signup``)
    or new addresses cannot sign in without proving ownership
    (``mailer_autoconfirm`` off): otherwise a verified JWT email proves
    the token signature but not that the address belongs to the holder.
    """

    disable_signup: bool = False
    mailer_autoconfirm: bool = True


class AuthAdminClient(Protocol):
    """Supabase Auth operations the users API needs (real or fake)."""

    async def invite_user(self, email: str) -> str | None:
        """Send an invite email; return the new user id.

        Returns ``None`` when mail delivery failed (GoTrue created nothing),
        so the caller can fall back to provisioning without email.
        Raises :class:`AuthUserExistsError` when the address is registered.
        """
        ...

    async def create_user(
        self, email: str, *, password: str | None = None, email_confirm: bool = False
    ) -> str:
        """Provision a user without sending email; return its id."""
        ...

    async def auth_settings(self) -> AuthSettings:
        """Read the public GoTrue settings for the invitation gate."""
        ...

    async def get_user(self, user_id: str) -> AuthUserInfo:
        """Read one user's contact facts; raise 404 when unknown."""
        ...

    async def delete_user(self, user_id: str) -> None:
        """Best-effort cleanup (tenant creation rollback); never raises."""
        ...

    async def send_recovery_email(self, email: str) -> None:
        """Trigger the password-recovery email (force reset)."""
        ...


class HttpxAuthAdminClient:
    """Live client over httpx (production; the fake covers tests)."""

    def __init__(self, base_url: str, service_key: str, anon_key: str) -> None:
        self._base_url = base_url
        self._service_key = service_key
        self._anon_key = anon_key
        self._settings_cache: tuple[float, AuthSettings] | None = None

    def _headers(self, *, service: bool) -> dict[str, str]:
        key = self._service_key if service else self._anon_key
        return {"apikey": key, "Authorization": f"Bearer {key}"}

    async def _post(
        self, path: str, payload: dict[str, object], *, service: bool
    ) -> httpx.Response:
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                return await client.post(
                    f"{self._base_url}{path}",
                    json=payload,
                    headers={**self._headers(service=service), "Content-Type": "application/json"},
                )
        except httpx.HTTPError as exc:
            raise errors.IntegrationError(f"auth admin API is unreachable: {exc}") from exc

    @staticmethod
    def _user_id(payload: object) -> str | None:
        if isinstance(payload, dict):
            user_id = payload.get("id")
            if isinstance(user_id, str) and user_id:
                return user_id
        return None

    @staticmethod
    def _already_registered(payload: object) -> bool:
        if not isinstance(payload, dict):
            return False
        message = payload.get("msg") or payload.get("message") or payload.get("error")
        return isinstance(message, str) and "already been registered" in message

    async def invite_user(self, email: str) -> str | None:
        response = await self._post("/auth/v1/invite", {"email": email}, service=True)
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if response.status_code == 200:
            user_id = self._user_id(payload)
            if user_id is None:
                raise errors.IntegrationError("auth admin API did not return a user id")
            return user_id
        if response.status_code in (400, 422) and self._already_registered(payload):
            raise AuthUserExistsError(email)
        if response.status_code >= 500:
            # Typically "Error sending invite email" without SMTP (local
            # stacks): GoTrue created nothing, so the caller provisions
            # without email and reports email_sent=False.
            logger.warning("invite email failed for %s: %s", email, response.status_code)
            return None
        raise errors.ValidationError(f"auth admin API rejected the invite ({response.status_code})")

    async def create_user(
        self, email: str, *, password: str | None = None, email_confirm: bool = False
    ) -> str:
        body: dict[str, object] = {"email": email, "email_confirm": email_confirm}
        if password is not None:
            body["password"] = password
        response = await self._post("/auth/v1/admin/users", body, service=True)
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if response.status_code in (200, 201):
            user_id = self._user_id(payload)
            if user_id is None:
                raise errors.IntegrationError("auth admin API did not return a user id")
            return user_id
        if response.status_code in (400, 422) and self._already_registered(payload):
            raise AuthUserExistsError(email)
        raise errors.ValidationError(f"auth admin API rejected the user ({response.status_code})")

    async def auth_settings(self) -> AuthSettings:
        """Read the public GoTrue settings, cached for 60 s (fail closed).

        ``GET /auth/v1/settings`` is public but needs the anon key header.
        Any transport or shape problem raises :class:`IntegrationError` so
        callers refuse invitation work instead of trusting stale unknowns.
        """
        now = time.monotonic()
        cached = self._settings_cache
        if cached is not None and now - cached[0] < SETTINGS_CACHE_TTL_SECONDS:
            return cached[1]
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(
                    f"{self._base_url}/auth/v1/settings",
                    headers={"apikey": self._anon_key},
                )
        except httpx.HTTPError as exc:
            raise errors.IntegrationError(f"auth settings are unreachable: {exc}") from exc
        if response.status_code >= 400:
            raise errors.IntegrationError(
                f"auth settings rejected the lookup ({response.status_code})"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise errors.IntegrationError("auth settings returned an unexpected response") from exc
        if not isinstance(payload, dict):
            raise errors.IntegrationError("auth settings returned an unexpected response")
        disable_signup = payload.get("disable_signup")
        mailer_autoconfirm = payload.get("mailer_autoconfirm")
        if not isinstance(disable_signup, bool) or not isinstance(mailer_autoconfirm, bool):
            raise errors.IntegrationError("auth settings are missing the signup flags")
        settings = AuthSettings(
            disable_signup=disable_signup, mailer_autoconfirm=mailer_autoconfirm
        )
        self._settings_cache = (now, settings)
        return settings

    async def get_user(self, user_id: str) -> AuthUserInfo:
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                response = await client.get(
                    f"{self._base_url}/auth/v1/admin/users/{user_id}",
                    headers=self._headers(service=True),
                )
        except httpx.HTTPError as exc:
            raise errors.IntegrationError(f"auth admin API is unreachable: {exc}") from exc
        if response.status_code == 404:
            raise errors.NotFound(f"Unknown user {user_id} in this tenant")
        if response.status_code >= 400:
            raise errors.IntegrationError(
                f"auth admin API rejected the user lookup ({response.status_code})"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise errors.IntegrationError("auth admin API returned an unexpected response") from exc
        if not isinstance(payload, dict):
            raise errors.IntegrationError("auth admin API returned an unexpected response")
        raw_email = payload.get("email")
        raw_last = payload.get("last_sign_in_at")
        raw_created = payload.get("created_at")
        return AuthUserInfo(
            id=user_id,
            email=raw_email if isinstance(raw_email, str) else None,
            last_sign_in_at=raw_last if isinstance(raw_last, str) else None,
            created_at=raw_created if isinstance(raw_created, str) else None,
        )

    async def delete_user(self, user_id: str) -> None:
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                await client.delete(
                    f"{self._base_url}/auth/v1/admin/users/{user_id}",
                    headers=self._headers(service=True),
                )
        except httpx.HTTPError as exc:
            logger.warning("auth admin cleanup could not delete user: %s", exc)

    async def send_recovery_email(self, email: str) -> None:
        # The public recovery endpoint sends the email; the service key is
        # never needed for this call.
        response = await self._post("/auth/v1/recover", {"email": email}, service=False)
        if response.status_code >= 400:
            raise errors.ValidationError(
                f"auth rejected the recovery email ({response.status_code})"
            )


_client: AuthAdminClient | None = None


def set_admin_client(client: AuthAdminClient | None) -> None:
    """Override the Auth Admin client (tests only)."""
    global _client
    _client = client


def get_admin_client() -> AuthAdminClient:
    """Return the process-wide client, building it from the environment once."""
    global _client
    if _client is None:
        url = os.environ.get("SUPABASE_URL", "").rstrip("/")
        service_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
        anon_key = os.environ.get("SUPABASE_ANON_KEY", "")
        if not url or not service_key or not anon_key:
            raise RuntimeError(
                "SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY / SUPABASE_ANON_KEY are not configured"
            )
        _client = HttpxAuthAdminClient(url, service_key, anon_key)
    return _client
