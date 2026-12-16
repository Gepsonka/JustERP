"""The ``crm.customers`` service: customer display names for other modules.

Sales copies a customer's name onto the invoices drafted from its orders
and delivery notes (issue #348); it asks this service instead of reading
``crm.customer``. An **internal** service: the name is a display label
copied into a document the caller is already allowed to create from the
source, never a record returned to a user, so no record rules apply.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Final
from uuid import UUID

if TYPE_CHECKING:
    import asyncpg

__all__ = ["CUSTOMERS_SERVICE", "CustomersService"]

#: Service (and feature) name other modules ask the registry for.
CUSTOMERS_SERVICE: Final = "crm.customers"


class CustomersService:
    """Registry service behind ``crm.customers`` (internal, see the module doc)."""

    async def names(
        self, connection: asyncpg.Connection, *, tenant_id: UUID, ids: Iterable[UUID]
    ) -> dict[UUID, str]:
        """Names of the live customers among ``ids``, in one query."""
        wanted = sorted({UUID(str(customer_id)) for customer_id in ids})
        if not wanted:
            return {}
        rows = await connection.fetch(
            "SELECT id, customer_name FROM crm.customer"
            " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL",
            tenant_id,
            wanted,
        )
        return {UUID(str(row["id"])): str(row["customer_name"]) for row in rows}
