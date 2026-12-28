from erp_core.definitions import (
    Columns,
    Currency,
    Data,
    Date,
    Decimal,
    Entity,
    FormView,
    Grid,
    Index,
    Link,
    ListView,
    Naming,
    Rows,
    Section,
    Select,
    Stored,
    Tab,
    Text,
    descending,
)

from .payment_allocation import PaymentAllocation


class PaymentEntry(Entity):
    """Payment Entry: money received from a customer or paid to a supplier
    (issue #61, ARCHITECTURE.md §20). Submittable: submitting posts one
    balanced voucher through the accounting posting service and moves the
    allocated invoices' outstanding amounts through the invoicing service;
    cancelling appends the reversals and restores those amounts.

    The unallocated remainder is an advance: it posts to the advance /
    clearing account in Payment Settings. Allocations name invoices by id
    (not a static link) because one payment can settle either invoice kind;
    the child guard checks the invoice amount, lifecycle and currency in
    the database too. `status` and `unallocated_amount` are server-managed.
    """

    table = "payments.payment_entry"
    submittable = True
    naming = Naming(series="PAY-.YYYY.-.#####")
    title_field = "name"
    search_fields = ["name", "party", "reference"]

    payment_type = Select(
        "Receive",
        "Pay",
        required=True,
        default="Receive",
        in_list_view=True,
        in_filter=True,
    )
    party = Data(
        required=True,
        in_list_view=True,
        in_filter=True,
        description="Customer (Receive) or supplier (Pay) display name",
    )
    posting_date = Date(required=True, in_list_view=True, in_filter=True)
    payment_account = Link(
        "accounting.Account",
        required=True,
        description="Bank or cash account debited (Receive) or credited (Pay)",
    )
    bank_account = Link(
        "payments.BankAccount",
        description="Optional bank master used to match imported statement lines",
    )
    amount = Currency(required=True, in_list_view=True, currency_field="currency_code")
    currency_code = Data(label="Currency", default="USD", in_list_view=True)
    exchange_rate = Decimal(
        description=(
            "Payment currency to base currency; resolved from Currency Rate when left empty"
        ),
    )
    base_currency = Data(read_only=True, in_list_view=True, column=Stored(default="USD"))
    reference = Data(
        in_list_view=True,
        in_filter=True,
        description="Cheque, transfer or bank reference",
    )
    statement_line = Link(
        "payments.BankStatementLine",
        label="Created from statement line",
        read_only=True,
        on_delete="set_null",
        description="The bank statement line this payment was created from",
    )
    status = Select(
        "Draft",
        "Submitted",
        "Cancelled",
        default="Draft",
        read_only=True,
        allow_on_submit=True,
        in_list_view=True,
        in_filter=True,
    )
    unallocated_amount = Currency(
        read_only=True,
        in_list_view=True,
        currency_field="currency_code",
        column=Stored(default=0),
        description="Part posted to the advance/clearing account (read-only)",
    )
    allocations = Rows("payments.PaymentAllocation")
    remarks = Text()

    checks = {
        "ck_payment_entry_amount": "amount > 0 AND amount < 10000000000000000",
        "ck_payment_entry_rate": (
            "exchange_rate IS NULL OR (exchange_rate > 0 AND exchange_rate < 10000000000000000)"
        ),
        "ck_payment_entry_unallocated": "unallocated_amount >= 0 AND unallocated_amount <= amount",
    }

    indexes = [Index("ix_payment_entry_posting_date", descending("posting_date"))]


class PaymentEntryForm(FormView):
    entity = PaymentEntry

    tab_details = Tab("Details")
    sec_main = Section(
        PaymentEntry.payment_type,
        PaymentEntry.party,
        PaymentEntry.posting_date,
        PaymentEntry.reference,
        PaymentEntry.payment_account,
        PaymentEntry.bank_account,
        PaymentEntry.currency_code,
        PaymentEntry.exchange_rate,
        PaymentEntry.base_currency,
        PaymentEntry.status,
        PaymentEntry.statement_line,
        columns=2,
    )
    sec_amount = Section(PaymentEntry.amount, PaymentEntry.unallocated_amount, label="Amount")
    sec_allocations = Section(
        Grid(
            PaymentEntry.allocations,
            PaymentAllocation.invoice_type,
            PaymentAllocation.invoice_name,
            PaymentAllocation.allocated_amount,
            prefix="allocation",
        ),
        label="Allocations",
    )
    sec_notes = Section(PaymentEntry.remarks, label="Notes")


class PaymentEntryList(ListView):
    entity = PaymentEntry

    tbl_payment_entries = Columns(
        PaymentEntry.party,
        PaymentEntry.posting_date,
        PaymentEntry.payment_type,
        PaymentEntry.status,
        PaymentEntry.amount,
        PaymentEntry.unallocated_amount,
        sort=descending("modified_at"),
    )
