from erp_core.definitions import (
    Currency,
    Data,
    Entity,
    Index,
    LineOf,
    Link,
    Percent,
    Quantity,
    Stored,
)


class DeliveryNoteLine(Entity):
    """Delivery Note Line: one shipped item on a delivery note (issue #48).
    `sales_order_line` names the order line this shipment delivers (set by
    `make-delivery`; may be left empty on manual lines, which then skip
    the over-delivery guard but still move stock). It is plain data, not a
    link: the engine refuses links at child rows, so the delivery guards
    validate the UUID against the note's order instead. `make-delivery`
    copies the rate, discount and tax rate of the order line, and invoices
    bill them. `discount_amount`, `tax_amount` and `amount` (tax included)
    are recomputed after every parent write, so that the notes of one order
    add up to it.
    """

    table = "sales.delivery_note_line"
    is_child = True

    item = Link("inventory.Item", required=True)
    qty = Quantity(label="Quantity", required=True)
    rate = Currency(currency_field="parent.currency_code", unit_price=True)
    sales_order_line = Data(
        line_of=LineOf(document="sales_order", entity="sales.SalesOrderLine"),
        column=Stored(type="uuid"),
        description="UUID of the sales order line this shipment delivers",
    )
    discount_percent = Percent(label="Discount %", default=0)
    tax_rate = Percent(label="Tax rate %", default=0)
    discount_amount = Currency(
        label="Discount",
        read_only=True,
        currency_field="parent.currency_code",
        description="Line discount in the note's currency, computed by the server",
    )
    tax_amount = Currency(
        label="Tax",
        read_only=True,
        currency_field="parent.currency_code",
        description="Line tax in the note's currency, computed by the server",
    )
    amount = Currency(read_only=True, currency_field="parent.currency_code")

    checks = {
        "ck_delivery_note_line_qty_positive": "qty > 0",
        "ck_delivery_note_line_discount_range": "discount_percent >= 0 AND discount_percent <= 100",
        "ck_delivery_note_line_tax_range": "tax_rate >= 0 AND tax_rate <= 100",
    }

    indexes = [
        Index(
            "ix_delivery_note_line_order_line",
            "sales_order_line",
            where="sales_order_line IS NOT NULL AND deleted_at IS NULL",
        ),
    ]
