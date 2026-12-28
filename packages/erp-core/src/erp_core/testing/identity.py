"""Test helpers for the sign-in service's identity database (issue #362).

Identity users live in the sidecar's own database (``<main>_identity``),
which no backend service connects to at run time. Tests stand in for the
sidecar: :func:`create_identity_user` and :func:`delete_identity_user`
write that database directly, and :class:`DatabaseIdentityDirectory` answers
the engine's directory reads (:mod:`erp_core.identity`) from it with the
sidecar's rules. The erp-core pytest plugin installs the directory for
every test session.

Tests that need a ``core."user"`` row create the identity user first, as
before; the kernel's write hook refuses a ``core."user"`` row whose id the
directory does not know.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Protocol
from urllib.parse import quote
from uuid import UUID

import asyncpg

from erp_core.identity import (
    IDENTITY_DATABASE_SUFFIX,
    IdentitySession,
    IdentityUser,
    identity_database_url,
)

__all__ = [
    "DatabaseIdentityDirectory",
    "create_identity_user",
    "delete_identity_user",
    "identity_connection",
]


class _Executor(Protocol):
    """An asyncpg-style connection to the main database."""

    async def execute(self, query: str, *args: object) -> str:
        """Run one statement and return its status tag."""
        ...


def _url_for(conn: object | None) -> str:
    """The identity database next to ``conn``'s database (else from the environment)."""
    if os.environ.get("IDENTITY_DATABASE_URL", "").strip() or conn is None:
        return identity_database_url()
    raw = getattr(conn, "unscoped", conn)
    params, addr = getattr(raw, "_params", None), getattr(raw, "_addr", None)
    if params is None or not isinstance(addr, tuple):
        return identity_database_url()
    user = quote(str(params.user), safe="")
    password = quote(str(params.password or ""), safe="")
    host, port = addr[0], addr[1]
    return (
        f"postgresql://{user}:{password}@{host}:{port}/{params.database}{IDENTITY_DATABASE_SUFFIX}"
    )


@asynccontextmanager
async def identity_connection(conn: object | None = None) -> AsyncIterator[asyncpg.Connection]:
    """A connection to the identity database (next to ``conn``'s database)."""
    connection = await asyncpg.connect(_url_for(conn))
    try:
        yield connection
    finally:
        await connection.close()


async def create_identity_user(
    conn: _Executor, user_id: UUID | str, email: str, *, email_verified: bool = False
) -> None:
    """Create one identity user (no password) with the given id and address.

    ``conn`` is a main-database connection; the user is written to the
    identity database next to it, as the sidecar's internal API would for an
    invitation. The address starts unverified unless ``email_verified``.
    """
    address = email.strip().lower()
    async with identity_connection(conn) as identity:
        await identity.execute(
            'INSERT INTO identity."user" (id, name, email, email_verified)'
            " VALUES ($1::uuid, split_part($2, '@', 1), $2, $3)",
            str(user_id),
            address,
            email_verified,
        )


async def delete_identity_user(conn: _Executor, user_id: UUID | str) -> None:
    """Delete one identity user and, like the old cascade, its kernel ``core."user"`` row."""
    async with identity_connection(conn) as identity:
        await identity.execute('DELETE FROM identity."user" WHERE id = $1::uuid', str(user_id))
    await conn.execute('DELETE FROM core."user" WHERE id = $1::uuid', str(user_id))


def _user(row: Any) -> IdentityUser:
    return IdentityUser(
        id=UUID(str(row["id"])),
        email=row["email"],
        email_verified=bool(row["email_verified"]),
        last_sign_in_at=row["last_sign_in_at"],
    )


class DatabaseIdentityDirectory:
    """:class:`erp_core.identity.IdentityDirectory` on the identity database (tests only).

    Same contract as the sidecar's internal API: unknown ids are left out,
    email matches are case-insensitive, sessions are the active ones newest
    first and never carry the token.
    """

    def __init__(self, url: str | None = None) -> None:
        self._url = url

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[asyncpg.Connection]:
        connection = await asyncpg.connect(self._url or identity_database_url())
        try:
            yield connection
        finally:
            await connection.close()

    async def user(self, user_id: UUID) -> IdentityUser | None:
        """One user, ``None`` when the identity database does not know the id."""
        return (await self.users([user_id])).get(UUID(str(user_id)))

    async def users(self, user_ids: Iterable[UUID]) -> dict[UUID, IdentityUser]:
        """The known users among ``user_ids``."""
        wanted = sorted({str(user_id) for user_id in user_ids})
        if not wanted:
            return {}
        async with self._connect() as connection:
            rows = await connection.fetch(
                'SELECT id, email, email_verified, last_sign_in_at FROM identity."user"'
                " WHERE id = ANY($1::uuid[])",
                wanted,
            )
        return {UUID(str(row["id"])): _user(row) for row in rows}

    async def find_user_id_by_email(self, email: str) -> UUID | None:
        """The user holding ``email`` (case-insensitive), if any."""
        async with self._connect() as connection:
            found = await connection.fetchval(
                'SELECT id FROM identity."user" WHERE lower(email) = lower($1) LIMIT 1',
                email.strip(),
            )
        return UUID(str(found)) if found is not None else None

    async def list_sessions(self, user_id: UUID) -> list[IdentitySession]:
        """The user's active sessions, newest first."""
        async with self._connect() as connection:
            rows = await connection.fetch(
                "SELECT id, created_at, updated_at, expires_at, ip_address, user_agent"
                " FROM identity.session WHERE user_id = $1 AND expires_at > now()"
                " ORDER BY created_at DESC",
                user_id,
            )
        return [
            IdentitySession(
                session_id=UUID(str(row["id"])),
                created_at=row["created_at"],
                refreshed_at=row["updated_at"],
                not_after=row["expires_at"],
                ip=row["ip_address"],
                user_agent=row["user_agent"],
            )
            for row in rows
        ]

    async def revoke_sessions(self, user_id: UUID, *, before: datetime | None = None) -> int:
        """Delete the user's sessions, only older ones with ``before``; the number deleted."""
        async with self._connect() as connection:
            status = await connection.execute(
                "DELETE FROM identity.session"
                " WHERE user_id = $1 AND ($2::timestamptz IS NULL OR created_at < $2)",
                user_id,
                before,
            )
        return int(status.split()[-1])
