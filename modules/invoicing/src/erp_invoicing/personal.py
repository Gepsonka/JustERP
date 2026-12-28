"""The other party's details on invoices, for the anonymization (issue #527).

An invoice holds its own copy of the name, address and tax number. A draft loses
it with the customer. An issued invoice, a cancelled one too, is an accounting
document: the law makes the company keep it as issued, for a number of years that
the company sets. After them it loses the copy as well.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import MAXYEAR, date
from typing import Any, Final
from uuid import UUID

from erp_invoicing.kinds import INVOICE_KINDS, PURCHASE_INVOICE, SALES_INVOICE

__all__ = ["DEFAULT_RETENTION_YEARS", "PERSONAL_COPIES_SERVICE", "InvoiceCopies"]

PERSONAL_COPIES_SERVICE: Final = "personal_copies.invoicing"

#: Without a setting: the longest period that is common in the EU.
DEFAULT_RETENTION_YEARS: Final = 10


class InvoiceCopies:
    """Where invoices hold copies, and until when issued ones are kept."""

    links: Mapping[str, Collection[tuple[str, str]]] = {
        "crm.Customer": ((SALES_INVOICE, "customer_id"),),
        "purchasing.Supplier": ((PURCHASE_INVOICE, "supplier_id"),),
    }
    #: A street, as people share a city; not the second line, which can be a floor.
    identifying: Mapping[str, Collection[str]] = {
        kind.entity: (kind.party_field, "tax_number", "party_address_line1")
        for kind in INVOICE_KINDS.values()
    }
    reason = "invoicing.retention.reason"

    async def issued(
        self, connection: Any, *, tenant_id: UUID, entity: str, ids: Collection[UUID]
    ) -> dict[UUID, tuple[str, date]]:
        """Number and last day to keep of the issued invoices among ``ids``.

        The years count from the end of the year of the posting date.
        """
        kind = INVOICE_KINDS.get(entity)
        if kind is None or not ids:
            return {}
        years = await connection.fetchval(
            "SELECT retention_years FROM invoicing.invoice_settings"
            " WHERE tenant_id = $1 AND deleted_at IS NULL",
            tenant_id,
        )
        rows = await connection.fetch(
            f"SELECT id, name, posting_date FROM {kind.parent_table}"  # noqa: S608 fixed names
            " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND docstatus <> 0",
            tenant_id,
            list(ids),
        )
        last = years or DEFAULT_RETENTION_YEARS
        return {
            row["id"]: (
                str(row["name"]),
                # A mistyped year may lead past the last one that a date can have.
                date(min(row["posting_date"].year + last, MAXYEAR), 12, 31),
            )
            for row in rows
        }
