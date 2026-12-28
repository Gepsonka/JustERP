from erp_core.definitions import (
    Columns,
    Data,
    Date,
    Decimal,
    Entity,
    Ledger,
    Link,
    ListView,
    Text,
    descending,
)

# The largest amounts and at most four decimals; the submit path holds the currency's own scale.
AMOUNTS_IN_BOUNDS = (
    "abs(debit) < 10000000000000000\n"
    "AND abs(credit) < 10000000000000000\n"
    "AND debit = round(debit, 4)\n"
    "AND credit = round(credit, 4)\n"
    "AND (transaction_amount IS NULL OR abs(transaction_amount) < 10000000000000000)\n"
    "AND (exchange_rate IS NULL OR abs(exchange_rate) < 10000000000000000)\n"
)


class GLEntry(Entity):
    """GLEntry: the append-only general ledger (issue #59, ARCHITECTURE.md
    §20, `apps/docs/public/authoring/ledgers.md`). One row per posting
    leg, never updated or deleted — corrections append reversals. Rows are
    written only by `erp_core.ledger.post_entries` from the Journal Entry
    submit path (and, later, invoices and payments through the posting
    service), never by the generic API (which refuses ledger writes with a
    400); reads stay open so auditors can list and inspect entries.

    The ledger dimensions are [account] and the amounts are [debit,
    credit]: the balance cache (`accounting.gl_entry_balance`, exposed as
    the read-only `accounting.AccountBalance` entity) sums both columns per
    account, and the net balance is debit minus credit. `allow_negative`
    stays false: both columns only grow, so the cache never goes below
    zero; reversals move it back toward zero but never past it.

    Voucher identity is the ledger posting link (`source_entity` /
    `source_id`): the module's `gl_voucher_balanced` write hook checks
    sum(debit) = sum(credit) per voucher on every posting, so an unbalanced
    voucher — including a partially posted one — never lands. Money is
    `numeric`, never float and never NaN/Infinity; `debit`/`credit` are the
    base-currency amounts (originals positive and one-sided, reversals
    negative and one-sided with `reversal_of` linking the original), and
    the transaction currency travels in `transaction_currency` /
    `transaction_amount` / `exchange_rate` when it differs from base.
    """

    table = "accounting.gl_entry"
    ledger = Ledger(dimensions=["account"], amounts=["debit", "credit"], allow_negative=False)

    account = Link("accounting.Account", required=True, in_list_view=True, in_filter=True)
    posting_date = Date(required=True, in_list_view=True, in_filter=True)
    debit = Decimal(required=True, in_list_view=True, company_currency=True)
    credit = Decimal(required=True, in_list_view=True, company_currency=True)
    transaction_currency = Data(in_list_view=True, in_filter=True)
    transaction_amount = Decimal(currency_field="transaction_currency")
    exchange_rate = Decimal()
    party_type = Data(in_list_view=True, in_filter=True)
    party = Data(in_list_view=True, in_filter=True)
    fiscal_year = Link("accounting.FiscalYear", in_list_view=True, in_filter=True)
    remarks = Text()

    checks = {
        "ck_gl_entry_txn_amount_non_negative": (
            "transaction_amount IS NULL OR transaction_amount >= 0"
        ),
        "ck_gl_entry_rate_positive": "exchange_rate IS NULL OR exchange_rate > 0",
        "ck_gl_entry_amounts_bounds": AMOUNTS_IN_BOUNDS,
        # Entries are positive and one-sided, reversals negative and one-sided.
        "ck_gl_entry_sides": (
            "(NOT is_reversal AND ((debit > 0 AND credit = 0) OR (credit > 0 AND debit = 0)))\n"
            "OR (is_reversal AND ((debit < 0 AND credit = 0) OR (credit < 0 AND debit = 0)))\n"
        ),
        "ck_gl_entry_reversal_link": "NOT is_reversal OR reversal_of IS NOT NULL",
    }


class GLEntryList(ListView):
    """The append-only general ledger for auditors. No form view — entries are posted by
    submitting a Journal Entry (later invoices and payments) and reversed by cancelling it,
    never edited.
    """

    entity = GLEntry

    tbl_gl_entries = Columns(
        GLEntry.posting_date,
        GLEntry.account,
        GLEntry.fiscal_year,
        GLEntry.debit,
        GLEntry.credit,
        GLEntry.party_type,
        GLEntry.party,
        sort=descending(GLEntry.posting_date),
    )
