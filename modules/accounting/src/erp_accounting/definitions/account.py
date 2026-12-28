from erp_core.definitions import (
    Check,
    Columns,
    Data,
    Entity,
    FormView,
    Link,
    ListView,
    Naming,
    Section,
    Select,
    Tab,
    Tree,
)


class Account(Entity):
    """Account: one node of the chart of accounts (issue #59, ARCHITECTURE.md
    §7, §20). A tree entity (`parent_account`, max depth 10): the first
    real user of the `descendant_of` filter, which subtree balance reports
    use to sum a group and everything below it. `account_code` is the
    business key (unique per tenant). Groups (`is_group`) organise the
    tree and hold no postings — the database refuses ledger rows against
    them. `currency` stays a plain ISO code text field: the optional
    masterdata module is only a `uses` feature, not a dependency (§9.12),
    so a link field must not target it — the submit path validates the
    code against `masterdata.Currency` only when that module is enabled.
    """

    table = "accounting.account"
    naming = Naming(series="ACC-.#####")
    title_field = "account_name"
    search_fields = ["account_code", "account_name"]
    tree = Tree(parent="parent_account", max_depth=10)

    account_code = Data(required=True, unique=True, in_list_view=True, in_filter=True)
    account_name = Data(required=True, in_list_view=True)
    root_type = Select(
        "Asset",
        "Liability",
        "Equity",
        "Income",
        "Expense",
        required=True,
        in_list_view=True,
        in_filter=True,
    )
    account_type = Select(
        "receivable",
        "payable",
        "bank",
        "cash",
        "stock",
        "tax",
        "depreciation",
        "fixed_asset",
        "none",
        default="none",
        in_list_view=True,
        in_filter=True,
    )
    parent_account = Link("accounting.Account", in_list_view=True)
    is_group = Check(default=False, in_list_view=True, in_filter=True)
    currency = Data(in_list_view=True, in_filter=True)
    disabled = Check(default=False, in_list_view=True, in_filter=True)

    # Another module may fall back to a seeded account (payments uses the
    # seeded Exchange Gain/Loss account). The code alone is no proof: a tenant
    # may create its own account with the same code.
    is_system = Check(
        label="Seeded",
        read_only=True,
        description="True for the accounts this module seeds on install",
    )


class AccountForm(FormView):
    entity = Account

    tab_details = Tab("Details")
    sec_main = Section(
        Account.account_code,
        Account.account_name,
        Account.root_type,
        Account.account_type,
        Account.parent_account,
        Account.is_group,
        Account.currency,
        Account.disabled,
        columns=2,
    )


class AccountList(ListView):
    entity = Account

    tbl_accounts = Columns(
        Account.account_code,
        Account.account_name,
        Account.root_type,
        Account.account_type,
        Account.is_group,
        Account.disabled,
        sort=Account.account_code,
    )
