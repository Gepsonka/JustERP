from erp_core.definitions import Table, column


# Apart from the run, because the change history keeps every column of a run
# for ever. The row is deleted when the run expires or a person is anonymized.
class RunContent(Table):
    """What a report run was asked for and what its file shows; never audited."""

    table = "reporting.run_content"
    primary_key = ["run_id"]

    run_id = column.Uuid(required=True)  # of `reporting.report_run`
    params = column.Json(default={})
    definition = column.Json(default={})

    # The report as it was written, and the rule its rows were chosen by.
    shown = column.Json(default={})

    # Why it failed, as `{code, params}`; can quote the parameters.
    failure = column.Json()

    checks = {
        "ck_run_content_params_object": "jsonb_typeof(params) = 'object'",
        "ck_run_content_definition_object": "jsonb_typeof(definition) = 'object'",
        "ck_run_content_shown_object": "jsonb_typeof(shown) = 'object'",
    }
