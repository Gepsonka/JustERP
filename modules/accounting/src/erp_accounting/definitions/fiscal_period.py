from erp_core.definitions import Check, Data, Date, Entity, Index, Link


class FiscalPeriod(Entity):
    """Fiscal Period: one month of a fiscal year (issue #59). Periods are
    generated for a year by the module route (twelve monthly rows) and
    carry their own open/closed state: posting a GL entry whose
    `posting_date` falls in a closed period is rejected for every writer
    (the module's posting guard write hook on `accounting.gl_entry`). Closing a period
    requires every earlier period of the tenant closed first (the close
    path enforces the order across years); reopening is permissioned and
    audit-logged. Periods of one tenant never overlap and always sit
    inside their fiscal year (the module's date guard write hook).
    """

    table = "accounting.fiscal_period"
    title_field = "period_name"
    search_fields = ["period_name"]

    fiscal_year = Link("accounting.FiscalYear", required=True, in_list_view=True, in_filter=True)
    period_name = Data(label="Period", required=True, in_list_view=True, in_filter=True)
    start_date = Date(required=True, in_list_view=True)
    end_date = Date(required=True, in_list_view=True)
    is_closed = Check(
        label="Closed",
        default=False,
        read_only=True,
        in_list_view=True,
        in_filter=True,
    )

    checks = {"ck_fiscal_period_range": "end_date >= start_date"}

    indexes = [
        Index(
            "uq_fiscal_period_year_name",
            "fiscal_year",
            "period_name",
            unique=True,
            where="deleted_at IS NULL",
        ),
        Index("ix_fiscal_period_dates", "start_date", "end_date"),
    ]
