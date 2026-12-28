from erp_core.definitions import (
    Currency,
    Data,
    Date,
    DateTime,
    Entity,
    Index,
    Link,
    Naming,
    Stored,
    descending,
)


class BankStatement(Entity):
    """Bank Statement: one imported statement batch for a bank account (issue
    #61). `source_hash` makes a re-import of the same file idempotent;
    `closing_balance` is the bank's closing figure the reconciliation
    report compares with the general ledger.
    """

    table = "payments.bank_statement"
    naming = Naming(series="BST-.YYYY.-.#####")
    title_field = "name"
    search_fields = ["name", "source_file_name"]

    bank_account = Link("payments.BankAccount", required=True, in_list_view=True, in_filter=True)
    statement_date = Date(required=True, in_list_view=True, in_filter=True)
    period_start = Date()
    period_end = Date()
    opening_balance = Currency(currency_field="currency_code", column=Stored(default=0))
    closing_balance = Currency(
        in_list_view=True,
        currency_field="currency_code",
        column=Stored(default=0),
    )
    currency_code = Data(label="Currency", default="USD")
    source_file_name = Data(label="Source file", in_list_view=True)
    source_hash = Data(description="Stable hash of the imported file (idempotent re-import)")
    # read-only, so not `required`: a write hook sets it
    imported_at = DateTime(read_only=True, column=Stored(nullable=False))

    checks = {
        "ck_bank_statement_opening": "abs(opening_balance) < 10000000000000000",
        "ck_bank_statement_closing": "abs(closing_balance) < 10000000000000000",
        "ck_bank_statement_period": (
            "period_start IS NULL OR period_end IS NULL OR period_end >= period_start"
        ),
    }

    indexes = [
        # Importing the same file again returns the statement it made the first time.
        Index(
            "uq_bank_statement_source",
            "bank_account",
            "source_hash",
            unique=True,
            where="source_hash IS NOT NULL AND deleted_at IS NULL",
        ),
        Index("ix_bank_statement_date", "bank_account", descending("statement_date")),
    ]
