"""An invitee's own pending invitations, across tenants (issue #362).

Formerly the SECURITY DEFINER SQL function ``core.my_pending_invitations``.
The accept page lists every pending invitation for the signed-in user's
verified email address, whatever tenant they currently belong to, so the
read is deliberately cross-tenant: it is keyed by the caller's own address
and returns only the invitation, the inviting tenant's name and slug, and
the invited role names. Expired invitations (``expires_at`` passed, even
while their status still says pending) and revoked or accepted ones are
never listed; the address matches case-insensitively.
"""

from __future__ import annotations

from typing import Any

__all__ = ["count_pending_invitations", "pending_invitations"]


async def pending_invitations(connection: Any, email: str) -> list[dict[str, Any]]:
    """The pending invitations for ``email`` in every tenant, newest first.

    ``connection`` is a plain pool connection (the invitee may belong to no
    tenant yet). Each row has ``invitation_id``, ``tenant_id``,
    ``tenant_name``, ``tenant_slug``, ``roles`` (sorted role names),
    ``role_profile_name``, ``user_type``, ``expires_at`` and ``created_at``.
    """
    rows = await connection.fetch(
        "SELECT i.id AS invitation_id, i.tenant_id, t.name AS tenant_name,"
        " t.slug AS tenant_slug,"
        " COALESCE((SELECT array_agg(r.name ORDER BY r.name)"
        " FROM core.role r"
        " WHERE r.tenant_id = i.tenant_id AND r.id = ANY (i.role_ids)), '{}') AS roles,"
        " rp.name AS role_profile_name, i.user_type, i.expires_at, i.created_at"
        " FROM core.invitation i"
        " JOIN core.tenant t ON t.id = i.tenant_id"
        " LEFT JOIN core.role_profile rp"
        " ON rp.id = i.role_profile_id AND rp.tenant_id = i.tenant_id"
        " WHERE lower(i.email) = lower($1) AND i.status = 'pending' AND i.expires_at > now()"
        " ORDER BY i.created_at DESC",
        email,
    )
    return [dict(row) for row in rows]


async def count_pending_invitations(connection: Any, email: str) -> int:
    """How many pending invitations ``email`` has in every tenant (only a number leaves)."""
    count = await connection.fetchval(
        "SELECT count(*) FROM core.invitation i"
        " WHERE lower(i.email) = lower($1) AND i.status = 'pending' AND i.expires_at > now()",
        email,
    )
    return int(count or 0)
