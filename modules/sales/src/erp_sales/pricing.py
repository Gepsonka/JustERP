"""Default unit-rate lookup behind ``sales.pricing`` (issue #48, §10.7).

``sales.pricing`` is the one place sales documents ask for a unit rate:
lines left without a ``rate`` default from this service before totals
are computed. The default reads the module's own ``sales.ItemPrice``
rows — the latest row for the item and currency whose validity range
covers the pricing date wins. Tenants with contracts, price lists or
customer-specific prices replace the service through the registry's
``override`` mechanism (same structural check as every other service);
the override must keep this signature. ``customer`` and ``quantity`` are
unused by the default and exist for those overrides.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Final
from uuid import UUID

import asyncpg
from erp_core.store import EntityStore

__all__ = ["PRICING_SERVICE", "DefaultPricingService", "lookup_item_price"]

#: Service name other modules ask the registry for (``ARCHITECTURE.md`` §10.7).
PRICING_SERVICE: Final = "sales.pricing"


async def lookup_item_price(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    item: UUID,
    currency: str,
    on_date: date,
) -> Decimal | None:
    """Latest ``sales.ItemPrice`` for ``item``/``currency`` covering ``on_date``.

    Open validity ends (``valid_from`` / ``valid_until`` null) mean since
    forever / no end. Returns ``None`` when no row covers the date — the
    caller (rate defaulting) then refuses the line instead of guessing.
    """
    store = await EntityStore.for_entity(connection, "sales.ItemPrice", tenant_id=tenant_id)
    row = await store.find_one(
        {
            "and": [
                {"field": "item", "op": "=", "value": str(item)},
                {"field": "currency_code", "op": "=", "value": currency},
                {
                    "or": [
                        {"field": "valid_from", "op": "is_null"},
                        {"field": "valid_from", "op": "<=", "value": on_date.isoformat()},
                    ]
                },
                {
                    "or": [
                        {"field": "valid_until", "op": "is_null"},
                        {"field": "valid_until", "op": ">=", "value": on_date.isoformat()},
                    ]
                },
            ]
        },
        order_by=["valid_from DESC NULLS LAST", "id DESC"],
    )
    if row is None:
        return None
    return Decimal(str(row["price"]))


class DefaultPricingService:
    """Registry service behind ``sales.pricing`` (``ARCHITECTURE.md`` §10.7).

    Thin async facade over :func:`lookup_item_price` so documents call
    one named service. All money stays :class:`~decimal.Decimal`.
    """

    async def price_for(
        self,
        connection: asyncpg.Connection,
        tenant_id: UUID,
        item: UUID,
        customer: UUID,
        quantity: Decimal,
        on_date: date,
        *,
        currency: str = "USD",
    ) -> Decimal | None:
        """Unit rate of ``item`` for ``customer`` in ``currency`` on ``on_date``.

        ``customer`` and ``quantity`` only matter to overrides (contract
        or volume pricing); the default prices per item and currency.
        Returns ``None`` when no price covers the date.
        """
        _ = (customer, quantity)
        return await lookup_item_price(
            connection, tenant_id=tenant_id, item=item, currency=currency, on_date=on_date
        )
