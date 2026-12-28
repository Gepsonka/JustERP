from erp_core.definitions import (
    Columns,
    Currency,
    Data,
    Date,
    Entity,
    FormView,
    Grid,
    Link,
    ListView,
    Naming,
    Rows,
    Section,
    Tab,
    Text,
    descending,
)

from .delivery_note_line import DeliveryNoteLine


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


class DeliveryNoteForm(FormView):
    entity = DeliveryNote

    tab_details = Tab("Details")
    sec_main = Section(
        DeliveryNote.customer,
        DeliveryNote.sales_order,
        DeliveryNote.posting_date,
        DeliveryNote.warehouse,
        DeliveryNote.currency_code,
        DeliveryNote.stock_entry,
        columns=2,
    )
    sec_lines = Section(
        Grid(
            DeliveryNote.lines,
            DeliveryNoteLine.item,
            DeliveryNoteLine.qty,
            DeliveryNoteLine.rate,
            DeliveryNoteLine.discount_percent,
            DeliveryNoteLine.tax_rate,
            DeliveryNoteLine.amount,
            prefix="line",
        ),
        label="Lines",
    )
    sec_totals = Section(
        DeliveryNote.subtotal,
        DeliveryNote.discount_total,
        DeliveryNote.tax_total,
        DeliveryNote.grand_total,
        label="Totals",
    )
    sec_notes = Section(DeliveryNote.notes, label="Notes")


class DeliveryNoteList(ListView):
    entity = DeliveryNote

    tbl_delivery_notes = Columns(
        DeliveryNote.customer,
        DeliveryNote.sales_order,
        DeliveryNote.posting_date,
        DeliveryNote.grand_total,
        sort=descending("modified_at"),
    )
