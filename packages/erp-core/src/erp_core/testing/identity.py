"""Test helpers for kernel and module test suites.

Identity users live in the auth sidecar's ``identity`` schema (issue #327).
Tests that need a ``core."user"`` row (every membership references one)
create the identity user first through :func:`create_identity_user`, on an
owner-level connection, exactly like the pgTAP suites do with
``identity.provision_user``. Deleting the identity user cascades into the
kernel rows.
"""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

__all__ = ["create_identity_user", "delete_identity_user"]


class _Executor(Protocol):
    """An asyncpg-style connection (only ``execute`` is used)."""

    async def execute(self, query: str, *args: object) -> str:
        """Run one statement and return its status tag."""
        ...


async def create_identity_user(
    conn: _Executor, user_id: UUID | str, email: str, *, email_verified: bool = False
) -> None:
    """Create one identity user (no password) with the given id and address.

    ``conn`` must be an owner-level connection (``DATABASE_URL``): the
    engine role has no access to ``identity.*``. The address starts
    unverified, like an invited account, unless ``email_verified`` is set.
    """
    await conn.execute(
        "SELECT identity.provision_user($1::uuid, $2, $3)",
        str(user_id),
        email,
        email_verified,
    )


async def delete_identity_user(conn: _Executor, user_id: UUID | str) -> None:
    """Delete one identity user; memberships and ``core."user"`` cascade."""
    await conn.execute('DELETE FROM identity."user" WHERE id = $1::uuid', str(user_id))
