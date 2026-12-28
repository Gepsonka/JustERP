from erp_core.definitions import Currency, Data, Date, Entity, Link, Naming, Rows, Select, Text


class SalesOrder(Entity):
    """Sales Order: the confirmed demand a quotation turns into (issue #48).
    Submittable: submitting flips the server-managed `status` from Draft
    to To Deliver (deliveries then move it to Completed; cancelling sets
    Cancelled). `source_quotation` links the Accepted quotation the order
    was made from; totals stay writable but server-computed like
    the quotation's. Only `delivery_date` may change after submit
    (`allow_on_submit`); everything else freezes with the lifecycle guard.
    """

    table = "sales.sales_order"
    submittable = True
    naming = Naming(series="SAL-ORD-.#####")
    title_field = "name"
    search_fields = ["name", "customer"]

    customer = Link("crm.Customer", required=True, in_list_view=True, in_filter=True)
    source_quotation = Link("sales.Quotation", in_list_view=True)
    order_date = Date(required=True, in_list_view=True)
    delivery_date = Date(allow_on_submit=True)
    currency_code = Data(label="Currency", default="USD", in_list_view=True)

    # `status` stays editable after submit (`allow_on_submit`) so the
    # lifecycle and delivery hooks can move it on the submitted document
    # (the kernel's lifecycle write hook freezes everything else); client edits are
    # still refused by the module's update guard.
    status = Select(
        "Draft",
        "To Deliver",
        "Completed",
        "Cancelled",
        default="Draft",
        allow_on_submit=True,
        in_list_view=True,
        in_filter=True,
    )
    lines = Rows("sales.SalesOrderLine")
    subtotal = Currency(in_list_view=True, currency_field="currency_code")
    discount_total = Currency(currency_field="currency_code")
    tax_total = Currency(currency_field="currency_code")
    grand_total = Currency(in_list_view=True, currency_field="currency_code")
    notes = Text()
