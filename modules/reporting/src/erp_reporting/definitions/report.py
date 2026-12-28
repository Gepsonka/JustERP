from erp_core.definitions import (
    Columns,
    Data,
    Entity,
    FormView,
    Json,
    ListView,
    Naming,
    Section,
    Select,
    Stored,
    descending,
)


class Report(Entity):
    """Saved report (issue #53): tenant-owned, shareable through the existing
    sharing model. Kind `builder` carries a no-code definition (entity +
    fields + filters + group by + aggregates + sort + limit, validated by
    the API schema); kind `query` points at a module YAML report
    (`query_name: "<module>.<name>"`). A report never carries its own
    access rules: everything it returns is what the CALLER may read.
    """

    table = "reporting.report"
    submittable = False
    people_only = True
    naming = Naming(series="RPT-.#####")
    title_field = "title"
    search_fields = ["name", "title", "entity_key"]

    title = Data(required=True, unique=True, in_list_view=True, in_filter=True)
    kind = Select(
        "builder",
        "query",
        required=True,
        default="builder",
        in_list_view=True,
        in_filter=True,
    )
    entity_key = Data(label="Entity", required=True, in_list_view=True, in_filter=True)
    query_name = Data(label="Query report", in_list_view=True, in_filter=True)
    definition = Json(required=True, column=Stored(default={}))
    allowed_roles = Json(default=[])

    checks = {
        "ck_report_title_length": "char_length(title) BETWEEN 1 AND 200",
        "ck_report_entity_key_length": "char_length(entity_key) BETWEEN 1 AND 300",
        "ck_report_query_name_length": (
            "query_name IS NULL OR char_length(query_name) BETWEEN 1 AND 300"
        ),
        "ck_report_definition_object": "jsonb_typeof(definition) = 'object'",
        "ck_report_allowed_roles_array": "jsonb_typeof(allowed_roles) = 'array'",
        # A query report names its YAML report, a builder report has none.
        "ck_report_kind_pointer": (
            "(kind = 'query' AND query_name IS NOT NULL)\n"
            "OR (kind = 'builder' AND query_name IS NULL)\n"
        ),
    }


class ReportForm(FormView):
    """The definition itself is edited in the report builder page, not in the raw form."""

    entity = Report

    s_main = Section(Report.title, Report.kind, Report.entity_key, Report.query_name)


class ReportList(ListView):
    entity = Report

    tbl_reports = Columns(
        Report.title, Report.kind, Report.entity_key, sort=descending("modified_at")
    )
