from erp_core.definitions import Currency, Entity, Link, Percent, Quantity


class QuotationLine(Entity):
    """Quotation Line: one priced item on a quotation (issue #48). A child
    table (`is_child`): rows are written only through the parent's `lines`
    field and freeze with the parent. `rate` may be left empty on write:
    the module fills it from the `sales.pricing` service before computing
    `amount` (qty x rate less the line discount plus the line tax, rounded
    with the document currency's rule). Like the header totals, `amount`
    stays writable but server-computed — the client never supplies it.
    """

    table = "sales.quotation_line"
    is_child = True

    item = Link("inventory.Item", required=True)
    qty = Quantity(label="Quantity", required=True)
    rate = Currency(currency_field="parent.currency_code", unit_price=True)
    discount_percent = Percent(label="Discount %", default=0)
    tax_rate = Percent(label="Tax rate %", default=0)
    amount = Currency(currency_field="parent.currency_code")

    checks = {
        "ck_quotation_line_qty_positive": "qty > 0",
        "ck_quotation_line_discount_range": "discount_percent >= 0 AND discount_percent <= 100",
        "ck_quotation_line_tax_range": "tax_rate >= 0 AND tax_rate <= 100",
    }
