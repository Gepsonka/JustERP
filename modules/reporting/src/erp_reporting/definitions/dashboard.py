from erp_core.definitions import (
    Columns,
    Data,
    Entity,
    FormView,
    Json,
    ListView,
    Naming,
    Section,
    Stored,
    descending,
)


class Dashboard(Entity):
    """Dashboard (issue #53): a titled layout of widgets. Each widget binds a
    saved report (or a query report) plus a column mapping to a number card
    or a chart (bar, line, pie via Recharts). Widgets render from live
    report runs with the VIEWER's permissions: a shared dashboard shows
    each viewer only the rows they may read.
    """

    table = "reporting.dashboard"
    submittable = False
    people_only = True
    naming = Naming(series="DSH-.#####")
    title_field = "title"
    search_fields = ["name", "title"]

    title = Data(required=True, unique=True, in_list_view=True, in_filter=True)
    layout = Json(required=True, column=Stored(default={"widgets": []}))
    allowed_roles = Json(default=[])

    checks = {
        "ck_dashboard_title_length": "char_length(title) BETWEEN 1 AND 200",
        "ck_dashboard_layout_object": "jsonb_typeof(layout) = 'object'",
        "ck_dashboard_allowed_roles_array": "jsonb_typeof(allowed_roles) = 'array'",
    }


class DashboardForm(FormView):
    """The widget layout is edited in the dashboard page, not in the raw form."""

    entity = Dashboard

    s_main = Section(Dashboard.title)


class DashboardList(ListView):
    entity = Dashboard

    tbl_dashboards = Columns(Dashboard.title, sort=descending("modified_at"))
