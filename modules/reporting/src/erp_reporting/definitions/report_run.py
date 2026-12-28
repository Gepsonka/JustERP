from erp_core.definitions import (
    Data,
    Entity,
    Index,
    Int,
    Naming,
    Select,
    Stored,
    column,
    descending,
)


class ReportRun(Entity):
    """Report run (issue #53): the job record for long reports and exports.
    Rows are written by the reporting API (never directly by tenants) and
    read through the status/download endpoints; the finished file lives in
    S3-compatible storage under the tenant prefix, never on the row. The record
    API only reads them (permissions.yaml): a file is judged by its row.
    """

    table = "reporting.report_run"
    label = "Report run"
    submittable = False
    people_only = True
    naming = Naming(series="RPTR-.#####")
    title_field = "name"
    search_fields = ["name", "entity_key"]

    # no form: the reporting API always writes it
    entity_key = Data(
        label="Entity",
        in_list_view=True,
        in_filter=True,
        column=Stored(nullable=False),
    )
    kind = Select("run", "export", required=True, default="run", in_list_view=True, in_filter=True)
    format = Select("csv", "xlsx", "pdf", required=True, default="csv", in_list_view=True)
    status = Select(
        "pending",
        "running",
        "done",
        "failed",
        "expired",
        required=True,
        default="pending",
        in_list_view=True,
        in_filter=True,
    )
    result_key = Data(read_only=True)
    result_size = Int(read_only=True)
    total_rows = Int(default=0, read_only=True)

    # Who ran it is for the reporting API only. What it ran, and what its file
    # shows, is in `reporting.run_content`.
    # Deleting a saved report keeps its runs, which then have no target.
    report_id = column.Link("reporting.Report", on_delete="set_null")
    query_name = column.Data()
    requested_by = column.Uuid()
    language = column.Data(required=True, default="en")  # of the file and the notice

    # More than `total_rows` when the report was longer than a file may be.
    found_rows = column.Int()
    expires_at = column.DateTime(required=True)
    finished_at = column.DateTime()

    # Set once the storage holds nothing of an expired run any more.
    file_gone_at = column.DateTime()

    checks = {
        "ck_report_run_query_name_length": (
            "query_name IS NULL OR char_length(query_name) BETWEEN 1 AND 300"
        ),
        "ck_report_run_entity_key_length": "char_length(entity_key) BETWEEN 1 AND 300",
        "ck_report_run_result_key_length": (
            "result_key IS NULL OR char_length(result_key) BETWEEN 1 AND 500"
        ),
        "ck_report_run_result_size": "result_size IS NULL OR result_size >= 0",
        "ck_report_run_total_rows": "total_rows >= 0",
        # One target at most; none for a definition, or once the saved report is deleted.
        "ck_report_run_target": "report_id IS NULL OR query_name IS NULL",
    }

    indexes = [
        Index("ix_report_run_recent", descending("created_at")),
        Index(
            "ix_report_run_requester",
            "requested_by",
            descending("created_at"),
            descending("id"),
        ),
    ]
