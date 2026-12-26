"""What draft receipts already hold of a purchase order (issue #456).

``make-receipt`` does not offer that quantity again, so repeated or
simultaneous requests do not draft the same goods twice, and its refusals
name the drafts in the way. Submitting a receipt counts submitted receipts
only (:func:`erp_purchasing.hooks.remaining_for_order`): goods that arrived
can always be received, whatever drafts lie around.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.competing_drafts import competing_drafts
from erp_core.sdk import EngineHandle

from erp_purchasing.hooks import lock_order
from erp_purchasing.totals import to_decimal

RECEIPT = "purchasing.PurchaseReceipt"


@dataclass(frozen=True, slots=True)
class ReceiptDrafts:
    """The draft receipts of one order: quantity per receipt, by order line."""

    engine: EngineHandle
    by_line: Mapping[UUID, Mapping[UUID, Decimal]]

    @classmethod
    async def load(cls, engine: EngineHandle, order_id: UUID) -> ReceiptDrafts:
        """Lock the order until the transaction ends, then count its drafts.

        Check the order before, and read it again after: what is read then
        includes whatever the requests before this one did.
        """
        connection = engine.tx.connection
        await lock_order(connection, tenant_id=engine.tenant_id, order_id=order_id)
        rows = await connection.fetch(
            "SELECT l.purchase_order_line AS order_line, r.id AS receipt, SUM(l.qty) AS qty"
            " FROM purchasing.purchase_receipt_line l"
            " JOIN purchasing.purchase_receipt r"
            " ON r.id = l.parent_id AND r.tenant_id = l.tenant_id"
            " WHERE l.tenant_id = $1 AND r.purchase_order = $2 AND r.docstatus = 0"
            " AND l.deleted_at IS NULL AND r.deleted_at IS NULL"
            " AND l.purchase_order_line IS NOT NULL"
            " GROUP BY l.purchase_order_line, r.id",
            engine.tenant_id,
            order_id,
        )
        by_line: dict[UUID, dict[UUID, Decimal]] = {}
        for row in rows:
            try:
                line_id = UUID(str(row["order_line"]))
            except ValueError:
                # The link is free text until the receipt is submitted, which
                # refuses this one. It holds no line of this order.
                continue
            held = by_line.setdefault(line_id, {})
            # One id can be written in more than one way.
            held[row["receipt"]] = held.get(row["receipt"], Decimal(0)) + to_decimal(row["qty"])
        return cls(engine, by_line)

    def left(self, line_id: UUID, remaining: Decimal) -> Decimal:
        """What of ``remaining`` no draft holds; never below zero."""
        held = sum(self.by_line.get(line_id, {}).values(), Decimal(0))
        return max(remaining - held, Decimal(0))

    async def in_the_way(self, line_id: UUID | None = None) -> dict[str, str]:
        """Message parameters that name the drafts of the order, or of one line."""
        lines = self.by_line.values() if line_id is None else [self.by_line.get(line_id, {})]
        receipts = {receipt for line in lines for receipt in line}
        return await competing_drafts(self.engine, RECEIPT, receipts)

    async def nothing_left(self, order: Mapping[str, Any]) -> errors.ConflictError:
        """The refusal of a receipt when the whole order is received or drafted."""
        return errors.ConflictError(
            f"purchasing.PurchaseOrder {order['name']} has nothing left to receive",
            code="purchasing.error.nothing_to_receive",
            params={"document": order["name"], **await self.in_the_way()},
        )
