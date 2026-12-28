from erp_core.definitions import (
    Columns,
    Currency,
    Data,
    Date,
    Entity,
    FormView,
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


class Quotation(Entity):
    """Quotation: the opening offer to a customer (issue #48). Quotations are not
    submittable: the quote moves Draft -> Sent -> Accepted (or Expired /
    Lost) through the writable `status` field, and an Accepted quotation
    converts to a Sales Order through `POST /api/v1/sales/quotations/{id}/make-order`.
    Totals are server-computed: `subtotal`, `discount_total`, `tax_total`
    and `grand_total` stay writable (so reads, lists and prints see them)
    but the module recomputes them from the lines after every create and
    update, overwriting anything the client supplied.
    """

    table = "sales.quotation"
    submittable = False
    naming = Naming(series="SAL-QTN-.#####")
    title_field = "name"
    search_fields = ["name", "customer"]

    customer = Link("crm.Customer", required=True, in_list_view=True, in_filter=True)
    valid_until = Date(required=True, in_list_view=True)
    currency_code = Data(label="Currency", default="USD", in_list_view=True)
    status = Select(
        "Draft",
        "Sent",
        "Accepted",
        "Expired",
        "Lost",
        default="Draft",
        in_list_view=True,
        in_filter=True,
    )
    lines = Rows("sales.QuotationLine")
    subtotal = Currency(in_list_view=True, currency_field="currency_code")
    discount_total = Currency(currency_field="currency_code")
    tax_total = Currency(currency_field="currency_code")
    grand_total = Currency(in_list_view=True, currency_field="currency_code")
    notes = Text()


class QuotationForm(FormView):
    entity = Quotation

    tab_details = Tab("Details")
    sec_main = Section(
        Quotation.customer,
        Quotation.valid_until,
        Quotation.currency_code,
        Quotation.status,
        columns=2,
    )
    sec_lines = Section(Quotation.lines, label="Lines")
    sec_totals = Section(
        Quotation.subtotal,
        Quotation.discount_total,
        Quotation.tax_total,
        Quotation.grand_total,
        label="Totals",
    )
    sec_notes = Section(Quotation.notes, label="Notes")


class QuotationList(ListView):
    entity = Quotation

    tbl_quotations = Columns(
        Quotation.customer,
        Quotation.valid_until,
        Quotation.status,
        Quotation.grand_total,
        sort=descending("modified_at"),
    )
