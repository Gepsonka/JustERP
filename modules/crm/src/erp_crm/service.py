"""The ``crm.customers`` service: customers for the documents of other modules.

Sales copies a customer's name onto the invoices drafted from its orders
and delivery notes (issue #348); it asks this service instead of reading
``crm.customer``. :meth:`CustomersService.names` is **internal**: the name is
a display label copied into a document the caller is already allowed to create
from the source, never a record returned to a user, so no record rules apply.

:meth:`CustomersService.billing_details` is not: it reads the customer and the
address with the rights of the caller, because an invoice shows them (issue #527).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.sdk import EngineHandle, list_documents, read_document

if TYPE_CHECKING:
    import asyncpg

__all__ = ["CUSTOMERS_SERVICE", "BillingDetails", "CustomersService"]

#: Service (and feature) name other modules ask the registry for.
CUSTOMERS_SERVICE: Final = "crm.customers"


_CUSTOMER: Final = "crm.Customer"
_ADDRESS: Final = "crm.Address"
_BILLING: Final = "Billing"

#: More addresses than any customer has; the oldest come first.
_ADDRESSES: Final = 200


@dataclass(frozen=True, slots=True)
class BillingDetails:
    """What an invoice says about a customer, as far as the caller may read it."""

    name: str | None
    tax_id: str | None
    #: The fields of ``crm.Address``; ``None`` when there is none to read.
    address: Mapping[str, Any] | None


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

    async def billing_details(
        self, engine: EngineHandle, *, customer_id: UUID
    ) -> BillingDetails | None:
        """The customer for an invoice, read with the rights of the caller.

        The billing address, else the oldest one. ``None`` when the caller may
        not read the customer, which looks the same as no such customer; an
        address the caller may not read looks like none.
        """
        try:
            customer = await read_document(engine, _CUSTOMER, customer_id)
        except (errors.NotFound, errors.PermissionDenied):
            return None
        try:
            page = await list_documents(
                engine,
                _ADDRESS,
                filters=json.dumps({"field": "customer", "op": "=", "value": str(customer_id)}),
                order_by="created_at",
                limit=_ADDRESSES,
            )
        except (errors.PermissionDenied, errors.ValidationError):
            # A field level can hide which customer an address belongs to. Then
            # the list refuses the filter, and there is no address to show either.
            addresses = []
        else:
            addresses = page["items"]
        billing = (item for item in addresses if item.get("kind") == _BILLING)
        return BillingDetails(
            name=customer.get("customer_name"),
            tax_id=customer.get("tax_id"),
            address=next(billing, addresses[0] if addresses else None),
        )
