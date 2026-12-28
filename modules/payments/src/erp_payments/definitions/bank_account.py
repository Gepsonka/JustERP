from erp_core.definitions import (
    Check,
    Columns,
    Data,
    Entity,
    FormView,
    Index,
    Link,
    ListView,
    Naming,
    Section,
)


class BankAccount(Entity):
    """Bank Account: the tenant's real-world bank or cash account (issue #61).
    `account` is the chart account postings and the reconciliation balance
    use; the statement identity fields help a human recognise the feed.
    """

    table = "payments.bank_account"
    naming = Naming(series="BANK-.#####")
    title_field = "bank_name"
    search_fields = ["name", "bank_name", "iban", "account_number"]

    bank_name = Data(required=True, in_list_view=True, in_filter=True)
    account_number = Data(in_list_view=True)
    iban = Data(label="IBAN")
    bic = Data(
        label="BIC",
        help="Also called SWIFT code. Customers in other countries need it to pay.",
    )
    account = Link(
        "accounting.Account",
        label="Ledger account",
        required=True,
        in_list_view=True,
        description="Chart account the bank balance posts to",
    )
    currency_code = Data(label="Currency", default="USD", in_list_view=True)
    active = Check(default=True, in_list_view=True)
    invoice_default = Check(
        label="Shown on invoices",
        default=False,
        help=(
            "Sales invoices in this currency show this account. Only one active account per"
            " currency can be the one."
        ),
    )

    indexes = [
        # A second one is refused by the hook, which names the first; two saved at the
        # same time meet here.
        Index(
            "uq_bank_account_invoice_default",
            "currency_code",
            unique=True,
            where="invoice_default AND active AND deleted_at IS NULL",
        ),
    ]


class BankAccountForm(FormView):
    entity = BankAccount

    sec_main = Section(
        BankAccount.bank_name,
        BankAccount.account_number,
        BankAccount.iban,
        BankAccount.bic,
        BankAccount.account,
        BankAccount.currency_code,
        BankAccount.active,
        BankAccount.invoice_default,
        columns=2,
    )


class BankAccountList(ListView):
    entity = BankAccount

    tbl_bank_accounts = Columns(
        BankAccount.bank_name,
        BankAccount.account_number,
        BankAccount.currency_code,
        BankAccount.active,
        sort=BankAccount.bank_name,
    )
