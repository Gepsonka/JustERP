from erp_core.definitions import Columns, Decimal, Entity, Link, ListView, descending


class AccountBalance(Entity):
    """Account Balance: the read-only balance cache of the general ledger
    (issue #59, ARCHITECTURE.md §20: "Never store a balance you cannot
    rebuild"). Its table is the generated `<entry table>_balance` cache
    that `erp_core.ledger.post_entries` and `ledger.rebuild_balances`
    maintain; nothing else ever writes it. Every grant on this entity is
    read-only (permissions.yaml), so the generic API can list and inspect
    balances but never change one — drift is repaired by the rebuild, not
    by edits. The net balance of an account is debit minus credit.
    """

    table = "accounting.gl_entry_balance"
    submittable = False

    account = Link("accounting.Account", read_only=True, in_list_view=True, in_filter=True)
    debit = Decimal(read_only=True, in_list_view=True, company_currency=True)
    credit = Decimal(read_only=True, in_list_view=True, company_currency=True)


class AccountBalanceList(ListView):
    """The read-only general-ledger balance cache. No form view — balances are rebuilt from the
    ledger, never edited.
    """

    entity = AccountBalance

    tbl_account_balances = Columns(
        AccountBalance.account,
        AccountBalance.debit,
        AccountBalance.credit,
        sort=descending("modified_at"),
    )
