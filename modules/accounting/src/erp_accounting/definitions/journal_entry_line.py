from erp_core.definitions import Data, Decimal, Entity, Link, Text

from .gl_entry import AMOUNTS_IN_BOUNDS


class JournalEntryLine(Entity):
    """Journal Entry Line: one balanced leg of a manual voucher (issue #59).
    A child table (`is_child`): rows are written only through the parent
    Journal Entry's `lines` field, never directly, and freeze once the
    entry is submitted (the child lifecycle guard). Exactly one of `debit`
    / `credit` is non-zero per line (the submit path enforces it); the
    document as a whole must balance (total debits = total credits).
    """

    table = "accounting.journal_entry_line"
    is_child = True

    account = Link("accounting.Account", required=True, in_grid=True)
    debit = Decimal(default=0, in_grid=True, company_currency=True)
    credit = Decimal(default=0, in_grid=True, company_currency=True)
    transaction_currency = Data()
    transaction_amount = Decimal(currency_field="transaction_currency")
    exchange_rate = Decimal()
    party_type = Data()
    party = Data(in_grid=True)
    remarks = Text(in_grid=True)

    checks = {
        "ck_journal_entry_line_debit_non_negative": "debit >= 0",
        "ck_journal_entry_line_credit_non_negative": "credit >= 0",
        "ck_journal_entry_line_txn_amount_non_negative": (
            "transaction_amount IS NULL OR transaction_amount >= 0"
        ),
        "ck_journal_entry_line_rate_positive": "exchange_rate IS NULL OR exchange_rate > 0",
        "ck_journal_entry_line_amounts_bounds": AMOUNTS_IN_BOUNDS,
    }
