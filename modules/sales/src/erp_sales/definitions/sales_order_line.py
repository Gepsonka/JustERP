from erp_core.definitions import Currency, Entity, Link, Percent, Quantity


class SalesOrderLine(Entity):
    """Sales Order Line: one confirmed item on a sales order (issue #48).
    Same shape as the quotation line: `rate` defaults from `sales.pricing`
    when left empty, `amount` is recomputed after every parent write.
    """

    table = "sales.sales_order_line"
    is_child = True

    item = Link("inventory.Item", required=True)
    qty = Quantity(label="Quantity", required=True)
    rate = Currency(currency_field="parent.currency_code", unit_price=True)
    discount_percent = Percent(label="Discount %", default=0)
    tax_rate = Percent(label="Tax rate %", default=0)
    amount = Currency(currency_field="parent.currency_code")

    checks = {
        "ck_sales_order_line_qty_positive": "qty > 0",
        "ck_sales_order_line_discount_range": "discount_percent >= 0 AND discount_percent <= 100",
        "ck_sales_order_line_tax_range": "tax_rate >= 0 AND tax_rate <= 100",
    }
