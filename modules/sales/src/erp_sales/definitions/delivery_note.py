from erp_core.definitions import Currency, Data, Date, Entity, Link, Naming, Rows, Text


class DeliveryNote(Entity):
    """Delivery Note: the shipment against a submitted sales order (issue
    #48). Submittable: submitting creates and submits an
    `inventory.StockEntry` of type Issue for the note's lines (same
    transaction, through the engine services) and stamps `stock_entry`;
    cancelling the note cancels that entry, whose reversals restore the
    bins. `sales_order` is required; each line optionally names the order
    line it delivers (`sales_order_line`), which is what the
    over-delivery guard and the delivered-quantity tracking read.
    Totals mirror the order (discount and tax default to zero per line),
    recomputed after every write. `stock_entry` is server-stamped on
    submit (client changes are refused by a write guard).
    """

    table = "sales.delivery_note"
    submittable = True
    naming = Naming(series="SAL-DN-.#####")
    title_field = "name"
    search_fields = ["name", "customer"]

    customer = Link("crm.Customer", required=True, in_list_view=True, in_filter=True)
    sales_order = Link("sales.SalesOrder", required=True, in_list_view=True, in_filter=True)
    posting_date = Date(required=True, in_list_view=True)
    warehouse = Link("inventory.Warehouse", required=True, in_list_view=True, in_filter=True)
    stock_entry = Link("inventory.StockEntry")
    currency_code = Data(label="Currency", default="USD", in_list_view=True)
    lines = Rows("sales.DeliveryNoteLine")
    subtotal = Currency(in_list_view=True, currency_field="currency_code")
    discount_total = Currency(currency_field="currency_code")
    tax_total = Currency(currency_field="currency_code")
    grand_total = Currency(in_list_view=True, currency_field="currency_code")
    notes = Text()
