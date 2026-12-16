"""Inventory services for other modules (issues #50 and #348, ``ARCHITECTURE.md`` §10.7).

``inventory.stock`` is the read facade over the Bin cache: Sales and
Purchasing ask it how much of an item is on hand through
``ctx.services.optional("inventory.stock")`` instead of querying the
balance table themselves. Balances derive from the ledger (Bin always
equals the ledger sum), so reads take no locks and never block postings.
It also reports a stock entry's workflow state, so a module that
created an entry (a delivery note) can cancel it.

``inventory.items`` answers which items exist and what they are called,
for many items at once, so Sales, Purchasing and Invoicing never read
``inventory.item``.

Both are **internal** services: they back validation, posting and
conversion payloads, never return records to a user, and so apply no
record rules or field permissions.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import asyncpg

__all__ = [
    "ITEMS_SERVICE",
    "STOCK_SERVICE",
    "EntryState",
    "ItemInfo",
    "ItemsService",
    "StockService",
    "read_balance",
]

#: Service names other modules ask the registry for (``ARCHITECTURE.md`` §10.7).
STOCK_SERVICE: Final = "inventory.stock"
ITEMS_SERVICE: Final = "inventory.items"


@dataclass(frozen=True, slots=True)
class EntryState:
    """A live stock entry's workflow state: ``docstatus`` and optimistic ``version``."""

    docstatus: int
    version: int


@dataclass(frozen=True, slots=True)
class ItemInfo:
    """One live (not deleted) item: its id, display name and stock UOM code."""

    id: UUID
    item_name: str
    uom: str | None


async def read_balance(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    item_id: UUID,
    warehouse_id: UUID | None = None,
) -> Decimal:
    """Bin quantity for one item (optionally one warehouse).

    ``warehouse_id`` omitted sums across warehouses. Unknown
    combinations read as zero — a missing Bin row and an empty Bin are
    the same stock answer. Every query filters the tenant explicitly, so
    the service is safe on any tenant-scoped connection.
    """
    if warehouse_id is None:
        total = await connection.fetchval(
            "SELECT COALESCE(SUM(qty), 0) FROM inventory.stock_ledger_entry_balance"
            " WHERE tenant_id = $1 AND item = $2 AND deleted_at IS NULL",
            tenant_id,
            item_id,
        )
    else:
        total = await connection.fetchval(
            "SELECT COALESCE(SUM(qty), 0) FROM inventory.stock_ledger_entry_balance"
            " WHERE tenant_id = $1 AND item = $2 AND warehouse = $3 AND deleted_at IS NULL",
            tenant_id,
            item_id,
            warehouse_id,
        )
    return Decimal(str(total))


async def list_balances(
    connection: asyncpg.Connection, *, tenant_id: UUID, item_id: UUID
) -> list[dict[str, Any]]:
    """Per-warehouse Bin rows for one item (empty when no stock)."""
    rows = await connection.fetch(
        "SELECT warehouse, qty FROM inventory.stock_ledger_entry_balance"
        " WHERE tenant_id = $1 AND item = $2 AND deleted_at IS NULL ORDER BY warehouse",
        tenant_id,
        item_id,
    )
    return [
        {"warehouse": UUID(str(row["warehouse"])), "qty": Decimal(str(row["qty"]))} for row in rows
    ]


class StockService:
    """Registry service behind ``inventory.stock`` (``ARCHITECTURE.md`` §10.7).

    Thin async facade over :func:`read_balance` so other modules call one
    named service instead of querying the balance table. All quantities
    stay :class:`~decimal.Decimal`.
    """

    async def get_balance(
        self,
        connection: asyncpg.Connection,
        tenant_id: UUID,
        item: UUID,
        warehouse: UUID | None = None,
    ) -> Decimal:
        """On-hand quantity of ``item`` (optionally in ``warehouse``)."""
        return await read_balance(
            connection, tenant_id=tenant_id, item_id=item, warehouse_id=warehouse
        )

    async def available(
        self,
        connection: asyncpg.Connection,
        tenant_id: UUID,
        item: UUID,
        warehouse: UUID | None = None,
    ) -> Decimal:
        """Quantity available to promise for ``item``.

        No reservation layer exists yet, so available equals on hand;
        reservations (Sales, Purchasing) will subtract here when they
        land, without changing the call shape.
        """
        return await read_balance(
            connection, tenant_id=tenant_id, item_id=item, warehouse_id=warehouse
        )

    async def entry_state(
        self, connection: asyncpg.Connection, *, tenant_id: UUID, entry_id: UUID
    ) -> EntryState | None:
        """The live stock entry's ``docstatus`` and ``version`` (``None`` when unknown)."""
        row = await connection.fetchrow(
            "SELECT docstatus, version FROM inventory.stock_entry"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            entry_id,
            tenant_id,
        )
        if row is None:
            return None
        return EntryState(docstatus=int(row["docstatus"]), version=int(row["version"]))


class ItemsService:
    """Registry service behind ``inventory.items`` (internal, see the module doc)."""

    async def items(
        self, connection: asyncpg.Connection, *, tenant_id: UUID, ids: Iterable[object]
    ) -> dict[UUID, ItemInfo]:
        """The live items among ``ids``, in one query (unknown or deleted ids are absent)."""
        wanted = sorted({UUID(str(item_id)) for item_id in ids if item_id is not None})
        if not wanted:
            return {}
        rows = await connection.fetch(
            "SELECT id, item_name, uom FROM inventory.item"
            " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL",
            tenant_id,
            wanted,
        )
        return {
            UUID(str(row["id"])): ItemInfo(
                id=UUID(str(row["id"])),
                item_name=str(row["item_name"]),
                uom=str(row["uom"]) if row["uom"] is not None else None,
            )
            for row in rows
        }
