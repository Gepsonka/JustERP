"""Stock balance service for other modules (issue #50, ``ARCHITECTURE.md`` §10.7).

``inventory.stock`` is the read facade over the Bin cache: Sales and
Purchasing ask it how much of an item is on hand through
``ctx.services.optional("inventory.stock")`` instead of querying the
balance table themselves. Balances derive from the ledger (Bin always
equals the ledger sum), so reads take no locks and never block postings.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import asyncpg

__all__ = ["STOCK_SERVICE", "StockService", "read_balance"]

#: Service name other modules ask the registry for (``ARCHITECTURE.md`` §10.7).
STOCK_SERVICE: Final = "inventory.stock"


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
