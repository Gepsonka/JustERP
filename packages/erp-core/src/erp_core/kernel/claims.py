"""Token claims: the one place they are decided (§15.1; was ``core.token_claims``).

The sign-in service asks for them (the engine's internal endpoint,
``erp_api.internal``) whenever it mints an access token. Since issue #362 the
sidecar no longer reads the main database, so the rules live here:

* the identity of a service account gets no claims here (``None``). Its tokens
  are made from a secret alone
  (:func:`erp_core.kernel.account_admin.secret_claims`), so a session of that
  identity, should one ever exist, is worth nothing;
* a person's tenant is the stored active tenant while they may work there, else
  the one of their other tenants that is not suspended and gave them a role
  last (ties: the lowest tenant id). Where they are deactivated they may not
  work, so being put out of one tenant locks nobody out of the others;
* a suspended tenant is named only when it is the stored one or there is no
  other: the app then says that it is suspended. The API refuses every request
  in it, and the token carries no roles;
* ``roles`` are the role names in that tenant, sorted;
* ``platform_admin`` is true only for users in ``core.platform_admin``;
* with no membership the claims carry no ``tenant_id`` (the API rejects
  such a token; signing in itself still works);
* no user id: no claims.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from erp_core.kernel.tenant_status import TENANT_SUSPENDED

__all__ = ["token_claims"]


async def token_claims(connection: Any, user_id: UUID | None) -> dict[str, Any] | None:
    """The access-token claims of a person (a plain main-database connection).

    ``None`` for the identity of a service account, deleted ones included.
    """
    if user_id is None:
        return {}
    if await connection.fetchval(
        "SELECT 1 FROM core.service_account WHERE auth_user_id = $1", user_id
    ):
        return None
    tenant = await connection.fetchrow(
        "SELECT r.tenant_id, t.status FROM core.user_role r"
        " JOIN core.tenant t ON t.id = r.tenant_id"
        " LEFT JOIN core.tenant_member m ON m.tenant_id = r.tenant_id AND m.user_id = r.user_id"
        ' LEFT JOIN core."user" u ON u.id = r.user_id'
        " WHERE r.user_id = $1 AND COALESCE(m.is_active, TRUE)"
        " ORDER BY (r.tenant_id IS NOT DISTINCT FROM u.active_tenant_id) DESC,"
        " (t.status = 'active') DESC, r.granted_at DESC, r.tenant_id LIMIT 1",
        user_id,
    )
    is_admin = bool(
        await connection.fetchval(
            "SELECT EXISTS (SELECT 1 FROM core.platform_admin p WHERE p.user_id = $1)", user_id
        )
    )
    if tenant is None:
        return {"principal_type": "user", "roles": [], "platform_admin": is_admin}
    roles = await connection.fetch(
        "SELECT r.name FROM core.user_role m"
        " JOIN core.role r ON r.id = m.role_id AND r.tenant_id = m.tenant_id"
        " WHERE m.user_id = $1 AND m.tenant_id = $2 ORDER BY r.name",
        user_id,
        tenant["tenant_id"],
    )
    return {
        "tenant_id": str(tenant["tenant_id"]),
        "principal_type": "user",
        "roles": [] if tenant["status"] == TENANT_SUSPENDED else [row["name"] for row in roles],
        "platform_admin": is_admin,
    }
