from erp_core.definitions import (
    Columns,
    Currency,
    Data,
    Date,
    Entity,
    FormView,
    Index,
    Link,
    ListView,
    Naming,
    Section,
    Select,
    Stored,
    descending,
)


class BankStatementLine(Entity):
    """Bank Statement Line: one signed transaction of an imported statement
    (issue #61). Deposit positive, withdrawal negative. A matched line is
    locked (a payments write hook): only the matching route can clear its
    payment link, and no field may change while it is matched.
    """

    table = "payments.bank_statement_line"
    naming = Naming(series="BSL-.YYYY.-.#####")
    title_field = "description"
    search_fields = ["name", "description", "reference"]

    bank_account = Link("payments.BankAccount", required=True, in_filter=True)
    statement = Link("payments.BankStatement", required=True, in_list_view=True, in_filter=True)
    line_date = Date(label="Date", required=True, in_list_view=True, in_filter=True)
    description_ = Data(required=True, in_list_view=True)
    amount = Currency(
        required=True,
        in_list_view=True,
        currency_field="currency_code",
        description="Deposit positive, withdrawal negative",
    )
    currency_code = Data(label="Currency", default="USD", in_list_view=True)
    reference = Data(in_list_view=True, in_filter=True)
    status = Select(
        "Unmatched",
        "Matched",
        default="Unmatched",
        read_only=True,
        in_list_view=True,
        in_filter=True,
    )
    payment_entry = Link("payments.PaymentEntry", read_only=True, in_list_view=True)
    matched_amount = Currency(
        read_only=True,
        currency_field="currency_code",
        column=Stored(default=0),
    )
    # a hook computes it for a manual line
    fingerprint = Data(
        server_default=True,
        column=Stored(nullable=False),
        description="Stable hash of the statement row (import idempotency)",
    )

    checks = {
        "ck_bank_statement_line_amount": "amount <> 0 AND abs(amount) < 10000000000000000",
        "ck_bank_statement_line_matched": "matched_amount >= 0 AND matched_amount <= abs(amount)",
    }

    indexes = [
        # The same row of a file is imported once.
        Index(
            "uq_bank_statement_line_fingerprint",
            "bank_account",
            "fingerprint",
            unique=True,
            where="deleted_at IS NULL",
        ),
        Index("ix_bank_statement_line_status", "statement", "status"),
    ]


class BankStatementLineForm(FormView):
    entity = BankStatementLine

    sec_main = Section(
        BankStatementLine.statement,
        BankStatementLine.bank_account,
        BankStatementLine.line_date,
        BankStatementLine.description_,
        BankStatementLine.amount,
        BankStatementLine.currency_code,
        BankStatementLine.reference,
        BankStatementLine.status,
        BankStatementLine.payment_entry,
        BankStatementLine.matched_amount,
        columns=2,
    )


class BankStatementLineList(ListView):
    entity = BankStatementLine

    tbl_bank_statement_lines = Columns(
        BankStatementLine.line_date,
        BankStatementLine.description_,
        BankStatementLine.reference,
        BankStatementLine.amount,
        BankStatementLine.status,
        BankStatementLine.payment_entry,
        sort=descending(BankStatementLine.line_date),
    )
