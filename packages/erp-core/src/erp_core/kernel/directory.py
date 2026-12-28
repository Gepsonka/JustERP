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

While the sign-in service is away, administrators still have to be able to put
somebody out: :func:`is_member` asks the main database only, and
:func:`list_tenant_users` can do without the addresses.

:func:`member_emails` is the narrow read modules get through the SDK
(:func:`erp_core.sdk.member_emails`, was ``notifications.recipient_email``):
addresses of the tenant's active role holders only, in one lookup.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Mapping
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.identity import IdentityUser, get_identity_directory

__all__ = ["is_member", "list_tenant_users", "member_emails"]

logger = logging.getLogger(__name__)

#: Longest wait for addresses an answer can do without. A change to a membership
#: holds its locks meanwhile.
_OPTIONAL_LOOKUP_SECONDS: Final = 2.0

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


async def is_member(connection: Any, tenant_id: UUID, user_id: UUID) -> bool:
    """Whether the person holds a role in the tenant, active or not."""
    return bool(
        await connection.fetchval(
            "SELECT EXISTS (SELECT 1 FROM core.user_role WHERE tenant_id = $1 AND user_id = $2)",
            tenant_id,
            user_id,
        )
    )


async def _known_if_answered(user_ids: list[UUID]) -> Mapping[UUID, IdentityUser] | None:
    """What the sign-in service knows of them; ``None`` when it does not answer soon."""
    try:
        async with asyncio.timeout(_OPTIONAL_LOOKUP_SECONDS):
            return await get_identity_directory().users(user_ids)
    except (errors.IntegrationError, TimeoutError) as exc:
        logger.warning("members are shown without their addresses: %s", exc or "no answer")
        return None


async def list_tenant_users(
    connection: Any, tenant_id: UUID, *, user_id: UUID | None = None, need_identity: bool = True
) -> list[dict[str, Any]]:
    """The members of ``tenant_id`` (only ``user_id`` when given), ordered by address.

    Each row has the old function's columns: ``user_id``, ``email``,
    ``display_name``, ``is_active``, ``user_type``, ``roles``,
    ``role_profiles``, ``module_profiles``, ``last_sign_in_at``,
    ``member_since`` and ``deactivated_at``. With ``need_identity=False`` the
    sign-in service may be away: ``email`` and ``last_sign_in_at`` are ``None`` then.
    """
    rows = await connection.fetch(_MEMBERS_SQL, tenant_id, user_id)
    if not rows:
        return []
    user_ids = [UUID(str(row["user_id"])) for row in rows]
    known = (
        await get_identity_directory().users(user_ids)
        if need_identity
        else await _known_if_answered(user_ids)
    )
    members: list[dict[str, Any]] = []
    for row in rows:
        identity = None if known is None else known.get(UUID(str(row["user_id"])))
        if known is not None and identity is None:
            continue
        member = dict(row)
        member["email"] = identity and identity.email
        member["last_sign_in_at"] = identity and identity.last_sign_in_at
        members.append(member)
    members.sort(
        key=lambda member: (member["email"] or member["display_name"] or "", str(member["user_id"]))
    )
    return members


async def member_emails(
    connection: Any, tenant_id: UUID, user_ids: Iterable[UUID]
) -> dict[UUID, str]:
    """The sign-in addresses of those of ``user_ids`` who may work in ``tenant_id``.

    Never another tenant's member and never a stranger: ids without a role
    in the tenant, deactivated members, and ids the sign-in service does not
    know, are left out.
    One query and one sidecar lookup however many ids are asked for.
    """
    wanted = sorted({UUID(str(user_id)) for user_id in user_ids}, key=str)
    if not wanted:
        return {}
    rows = await connection.fetch(
        "SELECT DISTINCT r.user_id FROM core.user_role r"
        " LEFT JOIN core.tenant_member m ON m.tenant_id = r.tenant_id AND m.user_id = r.user_id"
        " WHERE r.tenant_id = $1 AND r.user_id = ANY($2) AND COALESCE(m.is_active, TRUE)",
        tenant_id,
        wanted,
    )
    members = [UUID(str(row["user_id"])) for row in rows]
    if not members:
        return {}
    known = await get_identity_directory().users(members)
    return {user_id: known[user_id].email for user_id in members if user_id in known}
