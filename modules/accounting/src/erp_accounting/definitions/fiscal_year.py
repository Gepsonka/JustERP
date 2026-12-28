from erp_core.definitions import (
    Check,
    Columns,
    Data,
    Date,
    DateTime,
    Entity,
    FormView,
    ListView,
    Naming,
    Section,
    Tab,
    descending,
)


class FiscalYear(Entity):
    """Fiscal Year: one accounting year (issue #59). `year_name` is the
    business key (unique per tenant). Years never overlap per tenant: the
    module's overlap write hook refuses an overlapping range (an exclusion
    constraint would need the btree_gist
    extension, which optional modules must not require). Monthly periods
    (`accounting.FiscalPeriod`) are generated for a year by the posting
    service; year-end closing creates a closing journal (income/expense to
    retained earnings) and flips `is_closed`, reversible only by an
    explicit, audit-logged reopening.
    """

    table = "accounting.fiscal_year"
    naming = Naming(series="FY-.#####")
    title_field = "year_name"
    search_fields = ["year_name"]

    year_name = Data(
        label="Fiscal year",
        required=True,
        unique=True,
        in_list_view=True,
        in_filter=True,
    )
    start_date = Date(required=True, in_list_view=True)
    end_date = Date(required=True, in_list_view=True)
    is_closed = Check(
        label="Closed",
        default=False,
        read_only=True,
        in_list_view=True,
        in_filter=True,
    )
    closed_by = Data(read_only=True)
    closed_at = DateTime(read_only=True)

    checks = {"ck_fiscal_year_range": "end_date >= start_date"}


class FiscalYearForm(FormView):
    entity = FiscalYear

    tab_details = Tab("Details")
    sec_main = Section(
        FiscalYear.year_name,
        FiscalYear.start_date,
        FiscalYear.end_date,
        FiscalYear.is_closed,
        columns=2,
    )
    sec_close = Section(FiscalYear.closed_by, FiscalYear.closed_at, label="Closing")


class FiscalYearList(ListView):
    entity = FiscalYear

    tbl_fiscal_years = Columns(
        FiscalYear.year_name,
        FiscalYear.start_date,
        FiscalYear.end_date,
        FiscalYear.is_closed,
        sort=descending(FiscalYear.start_date),
    )
