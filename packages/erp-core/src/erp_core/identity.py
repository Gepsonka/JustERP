"""Sign-in data, read through the sign-in service (issue #362).

The BetterAuth sidecar (``apps/auth``) owns identity: users, their
addresses and verification state, sessions and credentials. Since #362
that data lives in the sidecar's own database (``<main>_identity`` on the
same Postgres instance), which no backend service connects to at run time.
Engine code asks the sidecar instead, through its internal API
(``/internal/v1``, bearer ``AUTH_INTERNAL_SECRET``), via the
:class:`IdentityDirectory` returned by :func:`get_identity_directory`.

Every engine caller of that API (this directory and the API's user
administration client, ``erp_api.auth_admin``) goes through one
:class:`SidecarClient`, which reuses one ``httpx.AsyncClient``.

An answer the engine cannot read (a body that is not the documented shape,
a bad id or timestamp, a 404 that does not say ``unknown_user``) is an
:class:`~erp_core.errors.IntegrationError`, never an empty answer: a wrong
``AUTH_INTERNAL_URL`` must not read as "no users" or "no sessions".

Modules do not import this module: it also ends sessions. They read member
addresses through the SDK (:func:`erp_core.sdk.member_emails`).

Tests install a directory that reads the identity database directly
(:class:`erp_core.testing.identity.DatabaseIdentityDirectory`, set by the
erp-core pytest plugin), so the kernel's suites need no running sidecar.
"""

from __future__ import annotations

import asyncio
import hmac
import os
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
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
    "SidecarClient",
    "SidecarIdentityDirectory",
    "close_sidecar_client",
    "get_identity_directory",
    "identity_database_url",
    "set_identity_directory",
    "sidecar_client",
    "use_sidecar",
]

#: Appended to the main database's name for the identity database's default name.
IDENTITY_DATABASE_SUFFIX: Final = "_identity"

#: The sidecar's internal API prefix.
INTERNAL_PREFIX: Final = "/internal/v1"

#: Timeout for one internal call (seconds).
REQUEST_TIMEOUT_SECONDS: Final = 10.0

#: Connection pool limits. Idle connections are dropped after 4 s, before the
#: sidecar closes them (Node's keep-alive is 5 s), so no request is sent on a
#: connection the other end is closing.
POOL_LIMITS: Final = httpx.Limits(
    max_connections=100, max_keepalive_connections=20, keepalive_expiry=4.0
)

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

    async def revoke_sessions(self, user_id: UUID, *, before: datetime | None = None) -> int:
        """End the user's sessions, only older ones with ``before``; how many (0: unknown user)."""
        ...


def _malformed(what: str) -> errors.IntegrationError:
    return errors.IntegrationError(f"the auth sidecar returned {what}")


def _uuid(raw: object, what: str) -> UUID:
    if not isinstance(raw, str):
        raise _malformed(f"{what} without an id")
    try:
        return UUID(raw)
    except ValueError as exc:
        raise _malformed(f"{what} whose id is not a UUID") from exc


def _timestamp(raw: object, what: str) -> datetime | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise _malformed(f"{what} with a timestamp that is not a string")
    try:
        return datetime.fromisoformat(raw)
    except ValueError as exc:
        raise _malformed(f"{what} with a timestamp it cannot read") from exc


def _user(raw: object) -> IdentityUser:
    if not isinstance(raw, Mapping):
        raise _malformed("a user that is not an object")
    email, verified = raw.get("email"), raw.get("email_verified")
    if not isinstance(email, str) or not isinstance(verified, bool):
        raise _malformed("a user without an address or verification flag")
    return IdentityUser(
        id=_uuid(raw.get("id"), "a user"),
        email=email,
        email_verified=verified,
        last_sign_in_at=_timestamp(raw.get("last_sign_in_at"), "a user"),
    )


def _session(raw: object) -> IdentitySession:
    if not isinstance(raw, Mapping):
        raise _malformed("a session that is not an object")
    created = _timestamp(raw.get("created_at"), "a session")
    not_after = _timestamp(raw.get("not_after"), "a session")
    if created is None or not_after is None:
        raise _malformed("a session without timestamps")
    ip, agent = raw.get("ip"), raw.get("user_agent")
    return IdentitySession(
        session_id=_uuid(raw.get("session_id"), "a session"),
        created_at=created,
        refreshed_at=_timestamp(raw.get("refreshed_at"), "a session"),
        not_after=not_after,
        ip=ip if isinstance(ip, str) else None,
        user_agent=agent if isinstance(agent, str) else None,
    )


def _list(payload: Mapping[str, object], key: str, action: str) -> list[object]:
    raw = payload.get(key)
    if not isinstance(raw, list):
        raise _malformed(f"a {action} answer without a {key!r} list")
    return raw


class SidecarClient:
    """The engine's one HTTP client for the sidecar's internal API.

    Reuses one ``httpx.AsyncClient`` (connection pool) per event loop
    instead of opening one per call, sends the bearer secret on every
    request and turns an unreachable sidecar into an ``IntegrationError``.
    """

    def __init__(
        self,
        base_url: str,
        internal_secret: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._secret = internal_secret
        self._transport = transport
        self._http: httpx.AsyncClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def _client(self) -> httpx.AsyncClient:
        # A pool belongs to the loop that opened it; a new loop (tests, a
        # CLI's asyncio.run per command) gets a pool of its own.
        loop = asyncio.get_running_loop()
        if self._http is None or self._http.is_closed or self._loop is not loop:
            self._http = httpx.AsyncClient(
                base_url=f"{self.base_url}{INTERNAL_PREFIX}",
                headers={"Authorization": f"Bearer {self._secret}"},
                timeout=REQUEST_TIMEOUT_SECONDS,
                limits=POOL_LIMITS,
                transport=self._transport,
            )
            self._loop = loop
        return self._http

    async def request(
        self,
        method: str,
        path: str,
        body: Mapping[str, object] | None = None,
        *,
        timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
    ) -> httpx.Response:
        """One call to ``/internal/v1{path}``; unreachable is an ``IntegrationError``."""
        try:
            return await self._client().request(method, path, json=body, timeout=timeout_seconds)
        except httpx.HTTPError as exc:
            raise errors.IntegrationError(f"the auth sidecar is unreachable: {exc}") from exc

    def has_secret(self, secret: str) -> bool:
        """Whether this client sends ``secret`` (constant time)."""
        return hmac.compare_digest(self._secret.encode(), secret.encode())

    async def aclose(self) -> None:
        """Close the running loop's pool; a later request opens a new one."""
        http, self._http = self._http, None
        if http is not None and self._loop is asyncio.get_running_loop():
            await http.aclose()


def _is_unknown_user(response: httpx.Response) -> bool:
    """A 404 that says the user is unknown (not a wrong URL or a missing route)."""
    if response.status_code != HTTPStatus.NOT_FOUND:
        return False
    try:
        payload = response.json()
    except ValueError:
        return False
    return isinstance(payload, Mapping) and payload.get("code") == "unknown_user"


class SidecarIdentityDirectory:
    """:class:`IdentityDirectory` over the sidecar's internal API (production)."""

    def __init__(self, client: SidecarClient) -> None:
        self._client = client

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
        response = await self._client.request("POST", "/users/lookup", body)
        payload = self._body(response, "user lookup")
        return [_user(item) for item in _list(payload, "users", "user lookup")]

    async def user(self, user_id: UUID) -> IdentityUser | None:
        """One user, ``None`` when the sign-in service does not know the id."""
        response = await self._client.request("GET", f"/users/{user_id}")
        if _is_unknown_user(response):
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
        response = await self._client.request("GET", f"/users/{user_id}/sessions")
        if _is_unknown_user(response):
            return []
        payload = self._body(response, "session list")
        sessions = [_session(item) for item in _list(payload, "sessions", "session list")]
        return sorted(sessions, key=lambda session: session.created_at, reverse=True)

    async def revoke_sessions(self, user_id: UUID, *, before: datetime | None = None) -> int:
        """End the user's sessions, only older ones with ``before``; how many (0: unknown user)."""
        body = None if before is None else {"before": before.isoformat()}
        response = await self._client.request("POST", f"/users/{user_id}/revoke-sessions", body)
        if _is_unknown_user(response):
            return 0
        revoked = self._body(response, "session revocation").get("revoked")
        if not isinstance(revoked, int) or isinstance(revoked, bool):
            raise _malformed("a session revocation answer without a 'revoked' count")
        return revoked


#: The sidecar of the running :func:`use_sidecar` block. Every task has its own,
#: so blocks that overlap in one process don't take each other's.
_chosen: ContextVar[IdentityDirectory | None] = ContextVar("erp_chosen_sidecar", default=None)


class _Slot:
    directory: IdentityDirectory | None = None
    client: SidecarClient | None = None
    sidecar: SidecarIdentityDirectory | None = None


def set_identity_directory(directory: IdentityDirectory | None) -> None:
    """Install the directory engine code uses (tests; ``None`` restores the default)."""
    _Slot.directory = directory


def sidecar_client() -> SidecarClient:
    """The process-wide client from ``AUTH_INTERNAL_URL``/``AUTH_INTERNAL_SECRET``.

    Built once and reused (one connection pool); rebuilt only when the
    environment names another sidecar or secret.
    """
    url = os.environ.get("AUTH_INTERNAL_URL", "").strip().rstrip("/")
    secret = os.environ.get("AUTH_INTERNAL_SECRET", "")
    if not url or not secret:
        raise errors.IntegrationError(
            "the sign-in service is not configured (AUTH_INTERNAL_URL / AUTH_INTERNAL_SECRET)"
        )
    client = _Slot.client
    if client is None or client.base_url != url or not client.has_secret(secret):
        client = SidecarClient(url, secret)
        _Slot.client = client
        _Slot.sidecar = None
    return client


async def close_sidecar_client() -> None:
    """Close the process-wide client's pool, if one was opened (API and worker shutdown)."""
    if _Slot.client is not None:
        await _Slot.client.aclose()


@asynccontextmanager
async def use_sidecar(base_url: str, internal_secret: str) -> AsyncIterator[None]:
    """Read sign-in data from this sidecar inside the block, whatever the environment says.

    For commands that take the sidecar's address as an option: the kernel
    write hooks then ask the same sidecar as the command itself. It holds for
    the task that enters the block and the ones started inside. The pool is
    closed afterwards.
    """
    client = SidecarClient(base_url, internal_secret)
    token = _chosen.set(SidecarIdentityDirectory(client))
    try:
        yield
    finally:
        _chosen.reset(token)
        await client.aclose()


def get_identity_directory() -> IdentityDirectory:
    """The one of :func:`use_sidecar`, the installed one, or the environment's sidecar."""
    chosen = _chosen.get()
    if chosen is not None:
        return chosen
    if _Slot.directory is not None:
        return _Slot.directory
    client = sidecar_client()
    if _Slot.sidecar is None:
        _Slot.sidecar = SidecarIdentityDirectory(client)
    return _Slot.sidecar
