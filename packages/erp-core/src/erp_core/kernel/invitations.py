"""Invitations: an invitee's pending ones and the acceptance checks (issue #362).

Formerly the SECURITY DEFINER SQL function ``core.my_pending_invitations``.
The accept page lists every pending invitation for the signed-in user's
verified email address, whatever tenant they currently belong to, so the
read is deliberately cross-tenant: it is keyed by the caller's own address
and returns only the invitation, the inviting tenant's name and slug, and
the invited role names. Expired invitations (``expires_at`` passed, even
while their status still says pending) and revoked or accepted ones are
never listed, nor are those of a suspended tenant; the address matches
case-insensitively.

:func:`check_invitation_acceptance` was the SECURITY DEFINER SQL function
``core.check_invitation_acceptance``: the checks an acceptance must pass
before the API writes the membership. Only the confirmed-email check needs
the sign-in service (:mod:`erp_core.identity`).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.identity import get_identity_directory
from erp_core.kernel.tenant_status import TENANT_SUSPENDED

__all__ = ["check_invitation_acceptance", "count_pending_invitations", "pending_invitations"]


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
        " JOIN core.tenant t ON t.id = i.tenant_id AND t.status = 'active'"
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


async def check_invitation_acceptance(
    connection: Any, invitation_id: UUID, user_id: UUID, email: str
) -> UUID:
    """The invitation's tenant when ``user_id`` (holding ``email``) may accept it.

    Raises :class:`errors.NotFound` for an unknown invitation,
    :class:`errors.PermissionDenied` when it was issued to another address or
    the pre-existing account's address is not confirmed, and
    :class:`errors.ValidationError` when it was revoked, accepted by someone
    else or has expired. An invitation the same user already accepted
    answers its tenant again (accepting twice is harmless). The caller locks
    the invitation row first.
    """
    invitation = await connection.fetchrow(
        "SELECT i.tenant_id, i.email, i.status, i.auth_user_id, i.preexisting_auth_user,"
        " i.expires_at <= now() AS past_due, t.status AS tenant_status"
        " FROM core.invitation i JOIN core.tenant t ON t.id = i.tenant_id"
        " WHERE i.id = $1",
        invitation_id,
    )
    if invitation is None:
        raise errors.NotFound("Unknown invitation in this tenant")
    if str(invitation["email"]).lower() != email.lower():
        raise errors.PermissionDenied("This invitation was issued to a different email address")
    if invitation["tenant_status"] == TENANT_SUSPENDED:
        raise errors.TenantSuspendedError
    tenant_id = UUID(str(invitation["tenant_id"]))
    status = invitation["status"]
    if status == "revoked":
        raise errors.ValidationError("This invitation was revoked")
    if status == "accepted":
        accepted_by = invitation["auth_user_id"]
        if accepted_by is not None and UUID(str(accepted_by)) == user_id:
            return tenant_id
        raise errors.ValidationError("This invitation was already accepted")
    # Expiry is computed (on the database clock), never transitioned here:
    # readers treat a past-due pending row as expired.
    if status == "expired" or invitation["past_due"]:
        raise errors.ValidationError("This invitation has expired")
    # Proven ownership for pre-existing accounts: whoever holds the address
    # must have confirmed it with the sign-in service. Accounts the invite
    # itself provisioned postdate the invitation and skip this check.
    if invitation["preexisting_auth_user"]:
        identity = await get_identity_directory().user(user_id)
        if identity is None or not identity.email_verified:
            raise errors.PermissionDenied("This account's email address is not confirmed")
    return tenant_id
