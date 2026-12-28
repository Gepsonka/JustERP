from erp_core.definitions import Index, Table, column, descending


# First a preview with a content hash and the confirmation to type, then an
# irreversible run.
class AnonymizationRun(Table):
    """One anonymization, from preview to result; only Tenant Admins reach it."""

    table = "compliance.anonymization_run"

    requested_by = column.Uuid(required=True)
    scope = column.Json(default={})
    preview = column.Json()
    preview_hash = column.Data()
    confirmation = column.Data()
    status = column.Select("preview", "running", "done", "failed", "cancelled", default="preview")
    cancel_requested = column.Check()
    result = column.Json()
    error = column.Text()
    created_at = column.DateTime(required=True)
    updated_at = column.DateTime(required=True)
    expires_at = column.DateTime(required=True)
    finished_at = column.DateTime()

    checks = {
        "ck_anonymization_run_scope_object": "jsonb_typeof(scope) = 'object'",
        "ck_anonymization_run_preview_object": (
            "preview IS NULL OR jsonb_typeof(preview) = 'object'"
        ),
        "ck_anonymization_run_result_object": "result IS NULL OR jsonb_typeof(result) = 'object'",
    }

    indexes = [Index("ix_anonymization_run_tenant_status", "status", descending("created_at"))]
