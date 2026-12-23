"""Sign-in data, read through the sign-in service (issue #362).

The BetterAuth sidecar (``apps/auth``) owns identity: users, their
addresses and verification state, sessions and credentials. Since #362
that data lives in the sidecar's own database (``<main>_identity`` on the
same Postgres instance), which no backend service connects to at run time.
Engine code asks the sidecar instead, through its internal API
(``/internal/v1``, bearer ``AUTH_INTERNAL_SECRET``), via the
:class:`IdentityDirectory` returned by :func:`get_identity_directory`.

Tests install a directory that reads the identity database directly
(:class:`erp_core.testing.identity.DatabaseIdentityDirectory`, set by the
erp-core pytest plugin), so the kernel's suites need no running sidecar.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus
from typing import Final, Protocol
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import httpx

from erp_core import errors

__all__ = [
    "IDENTITY_DATABASE_SUFFIX",
    "IdentityDirectory",
    "IdentitySession",
    "IdentityUser",
    "SidecarIdentityDirectory",
    "get_identity_directory",
    "identity_database_url",
    "set_identity_directory",
]

#: Appended to the main database's name for the identity database's default name.
IDENTITY_DATABASE_SUFFIX: Final = "_identity"

#: The sidecar's internal API prefix.
INTERNAL_PREFIX: Final = "/internal/v1"

#: Timeout for one internal call (seconds).
REQUEST_TIMEOUT_SECONDS: Final = 10.0

#: Most ids one lookup sends (the sidecar's own cap).
LOOKUP_BATCH: Final = 1000


def identity_database_url(database_url: str | None = None) -> str:
    """The identity database's URL: ``IDENTITY_DATABASE_URL``, else derived.

    The default is the main database's URL (``database_url``, else
    ``DATABASE_URL``) with ``_identity`` appended to the database name: the
    same instance and credentials, a database of its own.
    """
    explicit = os.environ.get("IDENTITY_DATABASE_URL", "").strip()
    if explicit:
        return explicit
    from erp_core.db import DEFAULT_DATABASE_URL

    main = database_url or os.environ.get("DATABASE_URL", "").strip() or DEFAULT_DATABASE_URL
    parts = urlsplit(main)
    name = parts.path.lstrip("/") or "postgres"
    return urlunsplit(parts._replace(path=f"/{name}{IDENTITY_DATABASE_SUFFIX}"))


@dataclass(frozen=True, slots=True)
class IdentityUser:
    """What the engine may know about one sign-in user."""

    id: UUID
    email: str
    email_verified: bool
    last_sign_in_at: datetime | None


@dataclass(frozen=True, slots=True)
class IdentitySession:
    """One active session of a user (never its token)."""

    session_id: UUID
    created_at: datetime
    refreshed_at: datetime | None
    not_after: datetime
    ip: str | None
    user_agent: str | None


class IdentityDirectory(Protocol):
    """The sign-in facts the engine reads (the sidecar's internal API)."""

    async def user(self, user_id: UUID) -> IdentityUser | None:
        """One user, ``None`` when the sign-in service does not know the id."""
        ...

    async def users(self, user_ids: Iterable[UUID]) -> dict[UUID, IdentityUser]:
        """The known users among ``user_ids`` (unknown ids are left out)."""
        ...

    async def find_user_id_by_email(self, email: str) -> UUID | None:
        """The user holding ``email`` (case-insensitive), if any."""
        ...

    async def list_sessions(self, user_id: UUID) -> list[IdentitySession]:
        """The user's active sessions, newest first."""
        ...

    async def revoke_sessions(self, user_id: UUID) -> int:
        """End every session of the user; the number ended (0 for an unknown user)."""
        ...


def _timestamp(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw:
        return None
    return datetime.fromisoformat(raw)


def _user(raw: object) -> IdentityUser | None:
    if not isinstance(raw, Mapping):
        return None
    user_id, email = raw.get("id"), raw.get("email")
    if not isinstance(user_id, str) or not isinstance(email, str):
        return None
    return IdentityUser(
        id=UUID(user_id),
        email=email,
        email_verified=raw.get("email_verified") is True,
        last_sign_in_at=_timestamp(raw.get("last_sign_in_at")),
    )


def _session(raw: Mapping[str, object]) -> IdentitySession:
    created, not_after = _timestamp(raw.get("created_at")), _timestamp(raw.get("not_after"))
    if created is None or not_after is None:
        raise errors.IntegrationError("the auth sidecar returned a session without timestamps")
    ip, agent = raw.get("ip"), raw.get("user_agent")
    return IdentitySession(
        session_id=UUID(str(raw.get("session_id"))),
        created_at=created,
        refreshed_at=_timestamp(raw.get("refreshed_at")),
        not_after=not_after,
        ip=ip if isinstance(ip, str) else None,
        user_agent=agent if isinstance(agent, str) else None,
    )


class SidecarIdentityDirectory:
    """:class:`IdentityDirectory` over the sidecar's internal API (production)."""

    def __init__(self, base_url: str, internal_secret: str) -> None:
        self._base_url = base_url.rstrip("/")
        self._secret = internal_secret

    async def _call(
        self, method: str, path: str, body: Mapping[str, object] | None = None
    ) -> httpx.Response:
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
                return await client.request(
                    method,
                    f"{self._base_url}{INTERNAL_PREFIX}{path}",
                    json=body,
                    headers={"Authorization": f"Bearer {self._secret}"},
                )
        except httpx.HTTPError as exc:
            raise errors.IntegrationError(f"the auth sidecar is unreachable: {exc}") from exc

    @staticmethod
    def _body(response: httpx.Response, action: str) -> Mapping[str, object]:
        if response.status_code >= HTTPStatus.BAD_REQUEST:
            raise errors.IntegrationError(
                f"the auth sidecar refused the {action} ({response.status_code})"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise errors.IntegrationError(
                f"the auth sidecar's {action} answer is not JSON"
            ) from exc
        if not isinstance(payload, Mapping):
            raise errors.IntegrationError(f"the auth sidecar's {action} answer is not an object")
        return payload

    async def _lookup(self, body: Mapping[str, object]) -> list[IdentityUser]:
        payload = self._body(await self._call("POST", "/users/lookup", body), "user lookup")
        raw = payload.get("users")
        found = [_user(item) for item in raw] if isinstance(raw, list) else []
        return [user for user in found if user is not None]

    async def user(self, user_id: UUID) -> IdentityUser | None:
        """One user, ``None`` when the sign-in service does not know the id."""
        response = await self._call("GET", f"/users/{user_id}")
        if response.status_code == HTTPStatus.NOT_FOUND:
            return None
        return _user(self._body(response, "user read"))

    async def users(self, user_ids: Iterable[UUID]) -> dict[UUID, IdentityUser]:
        """The known users among ``user_ids`` (unknown ids are left out)."""
        wanted = sorted({str(user_id) for user_id in user_ids})
        found: dict[UUID, IdentityUser] = {}
        for start in range(0, len(wanted), LOOKUP_BATCH):
            batch = wanted[start : start + LOOKUP_BATCH]
            found.update((user.id, user) for user in await self._lookup({"ids": batch}))
        return found

    async def find_user_id_by_email(self, email: str) -> UUID | None:
        """The user holding ``email`` (case-insensitive), if any."""
        users = await self._lookup({"email": email.strip().lower()})
        return users[0].id if users else None

    async def list_sessions(self, user_id: UUID) -> list[IdentitySession]:
        """The user's active sessions, newest first."""
        response = await self._call("GET", f"/users/{user_id}/sessions")
        if response.status_code == HTTPStatus.NOT_FOUND:
            return []
        raw = self._body(response, "session list").get("sessions")
        sessions = (
            [_session(item) for item in raw if isinstance(item, Mapping)]
            if isinstance(raw, list)
            else []
        )
        return sorted(sessions, key=lambda session: session.created_at, reverse=True)

    async def revoke_sessions(self, user_id: UUID) -> int:
        """End every session of the user; the number ended (0 for an unknown user)."""
        response = await self._call("POST", f"/users/{user_id}/revoke-sessions")
        if response.status_code == HTTPStatus.NOT_FOUND:
            return 0
        revoked = self._body(response, "session revocation").get("revoked")
        return revoked if isinstance(revoked, int) else 0


class _Slot:
    directory: IdentityDirectory | None = None


def set_identity_directory(directory: IdentityDirectory | None) -> None:
    """Install the directory engine code uses (tests; ``None`` restores the default)."""
    _Slot.directory = directory


def get_identity_directory() -> IdentityDirectory:
    """The installed directory, else the sidecar from ``AUTH_INTERNAL_URL``/``_SECRET``."""
    if _Slot.directory is not None:
        return _Slot.directory
    url = os.environ.get("AUTH_INTERNAL_URL", "").strip()
    secret = os.environ.get("AUTH_INTERNAL_SECRET", "")
    if not url or not secret:
        raise errors.IntegrationError(
            "the sign-in service is not configured (AUTH_INTERNAL_URL / AUTH_INTERNAL_SECRET)"
        )
    return SidecarIdentityDirectory(url, secret)
