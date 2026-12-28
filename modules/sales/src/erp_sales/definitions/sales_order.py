from erp_core.definitions import (
    Board,
    Columns,
    Currency,
    Data,
    Date,
    Entity,
    FormView,
    KanbanView,
    Link,
    ListView,
    Naming,
    Rows,
    Section,
    Select,
    Tab,
    Text,
    descending,
)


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


class SalesOrderForm(FormView):
    entity = SalesOrder

    tab_details = Tab("Details")
    sec_main = Section(
        SalesOrder.customer,
        SalesOrder.source_quotation,
        SalesOrder.order_date,
        SalesOrder.delivery_date,
        SalesOrder.currency_code,
        SalesOrder.status,
        columns=2,
    )
    sec_lines = Section(SalesOrder.lines, label="Lines")
    sec_totals = Section(
        SalesOrder.subtotal,
        SalesOrder.discount_total,
        SalesOrder.tax_total,
        SalesOrder.grand_total,
        label="Totals",
    )
    sec_notes = Section(SalesOrder.notes, label="Notes")


class SalesOrderKanban(KanbanView):
    """Sales Order kanban board (ARCHITECTURE.md §17.1). Columns come from the `status` select
    choices, so the board stays in sync with the entity; `column_order` only pins their left-to-
    right order and `show_empty` keeps values with no cards visible as drop targets.
    """

    entity = SalesOrder

    kb_sales_orders = Board(
        group_by=SalesOrder.status,
        title_field="name",
        card_fields=[SalesOrder.customer, SalesOrder.order_date, SalesOrder.grand_total],
        badge_fields=[SalesOrder.status],
        column_order=["Draft", "To Deliver", "Completed", "Cancelled"],
        show_empty=True,
        card_limit=20,
    )


class SalesOrderList(ListView):
    entity = SalesOrder

    tbl_sales_orders = Columns(
        SalesOrder.customer,
        SalesOrder.order_date,
        SalesOrder.status,
        SalesOrder.grand_total,
        sort=descending("modified_at"),
    )
