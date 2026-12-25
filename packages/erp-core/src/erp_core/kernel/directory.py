"""The tenant member directory (issue #362; was ``core.list_tenant_users``).

One row per member of a tenant: the kernel's membership facts (roles,
profiles, active flag, user type, member since) from the main database,
joined in Python with the sign-in facts (address, last sign-in) the
sign-in service owns (:mod:`erp_core.identity`).

The rules the SQL function held:

* a member is a user holding at least one role in the tenant;
* roles and profiles are the tenant's own, never another tenant's;
* a member with no ``core.tenant_member`` row counts as active and of
  type ``system``;
* a member the sign-in service does not know is left out (the old inner
  join on ``identity."user"``);
* rows are ordered by address.

:func:`member_emails` is the narrow read modules get through the SDK
(:func:`erp_core.sdk.member_emails`, was ``notifications.recipient_email``):
addresses of the tenant's role holders only, in one lookup.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Final
from uuid import UUID

from erp_core.identity import get_identity_directory

__all__ = ["list_tenant_users", "member_emails"]

_MEMBERS_SQL: Final = """
SELECT
  u.id AS user_id,
  u.display_name,
  coalesce(m.is_active, true) AS is_active,
  coalesce(m.user_type, 'system') AS user_type,
  coalesce((
    SELECT array_agg(DISTINCT r.name ORDER BY r.name)
    FROM core.user_role ur
    JOIN core.role r ON r.id = ur.role_id AND r.tenant_id = ur.tenant_id
    WHERE ur.tenant_id = $1 AND ur.user_id = u.id
  ), '{}') AS roles,
  coalesce((
    SELECT array_agg(DISTINCT rp.name ORDER BY rp.name)
    FROM core.user_role_profile urp
    JOIN core.role_profile rp ON rp.id = urp.profile_id AND rp.tenant_id = urp.tenant_id
    WHERE urp.tenant_id = $1 AND urp.user_id = u.id
  ), '{}') AS role_profiles,
  coalesce((
    SELECT array_agg(DISTINCT mp.name ORDER BY mp.name)
    FROM core.user_module_profile ump
    JOIN core.module_profile mp ON mp.id = ump.profile_id AND mp.tenant_id = ump.tenant_id
    WHERE ump.tenant_id = $1 AND ump.user_id = u.id
  ), '{}') AS module_profiles,
  m.created_at AS member_since,
  m.deactivated_at
FROM core."user" u
LEFT JOIN core.tenant_member m ON m.tenant_id = $1 AND m.user_id = u.id
WHERE EXISTS (
  SELECT 1 FROM core.user_role ur WHERE ur.tenant_id = $1 AND ur.user_id = u.id
)
AND ($2::uuid IS NULL OR u.id = $2::uuid)
"""


async def list_tenant_users(
    connection: Any, tenant_id: UUID, *, user_id: UUID | None = None
) -> list[dict[str, Any]]:
    """The members of ``tenant_id`` (only ``user_id`` when given), ordered by address.

    Each row has the old function's columns: ``user_id``, ``email``,
    ``display_name``, ``is_active``, ``user_type``, ``roles``,
    ``role_profiles``, ``module_profiles``, ``last_sign_in_at``,
    ``member_since`` and ``deactivated_at``.
    """
    rows = await connection.fetch(_MEMBERS_SQL, tenant_id, user_id)
    if not rows:
        return []
    known = await get_identity_directory().users(UUID(str(row["user_id"])) for row in rows)
    members: list[dict[str, Any]] = []
    for row in rows:
        identity = known.get(UUID(str(row["user_id"])))
        if identity is None:
            continue
        member = dict(row)
        member["email"] = identity.email
        member["last_sign_in_at"] = identity.last_sign_in_at
        members.append(member)
    members.sort(key=lambda member: (member["email"], str(member["user_id"])))
    return members


async def member_emails(
    connection: Any, tenant_id: UUID, user_ids: Iterable[UUID]
) -> dict[UUID, str]:
    """The sign-in addresses of those of ``user_ids`` who hold a role in ``tenant_id``.

    Never another tenant's member and never a stranger: ids without a role
    in the tenant, and ids the sign-in service does not know, are left out.
    One query and one sidecar lookup however many ids are asked for.
    """
    wanted = sorted({UUID(str(user_id)) for user_id in user_ids}, key=str)
    if not wanted:
        return {}
    rows = await connection.fetch(
        "SELECT DISTINCT user_id FROM core.user_role WHERE tenant_id = $1 AND user_id = ANY($2)",
        tenant_id,
        wanted,
    )
    members = [UUID(str(row["user_id"])) for row in rows]
    if not members:
        return {}
    known = await get_identity_directory().users(members)
    return {user_id: known[user_id].email for user_id in members if user_id in known}
