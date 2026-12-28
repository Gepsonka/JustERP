from erp_core.definitions import Index, Table, column, descending


# Uploads and results live on the row, with a size cap, until files move to the
# attachment store. Rows expire after `RESULT_TTL_DAYS`.
class TransferJob(Table):
    """One import or export, its files and its progress; only its own API reads it."""

    table = "import_export.transfer_job"

    kind = column.Select("import", "export", required=True)
    entity_key = column.Data(required=True)
    status = column.Select(
        "preview",
        "pending",
        "running",
        "done",
        "failed",
        "expired",
        default="preview",
    )
    requested_by = column.Uuid(required=True)
    params = column.Json(default={})
    file_name = column.Data()
    content_type = column.Data()
    file_data = column.Binary()
    result_name = column.Data()
    result_type = column.Data()
    result_data = column.Binary()

    # Field names, record ids and rules of the result file; checked again on download.
    shown = column.Json(default={})
    total_rows = column.Int(default=0)
    done_rows = column.Int(default=0)
    failed_rows = column.Int(default=0)
    summary = column.Json(default={})
    expires_at = column.DateTime(required=True)
    created_at = column.DateTime(required=True)
    updated_at = column.DateTime(required=True)

    checks = {
        "ck_transfer_job_entity_key_length": "char_length(entity_key) BETWEEN 1 AND 300",
        "ck_transfer_job_params_object": "jsonb_typeof(params) = 'object'",
        "ck_transfer_job_summary_object": "jsonb_typeof(summary) = 'object'",
        "ck_transfer_job_file_size": (
            "file_data IS NULL OR octet_length(file_data) <= 10 * 1024 * 1024"
        ),
        "ck_transfer_job_result_size": (
            "result_data IS NULL OR octet_length(result_data) <= 25 * 1024 * 1024"
        ),
        "ck_transfer_job_total_rows_nonnegative": "total_rows >= 0",
        "ck_transfer_job_done_rows_nonnegative": "done_rows >= 0",
        "ck_transfer_job_failed_rows_nonnegative": "failed_rows >= 0",
    }

    indexes = [
        Index("ix_transfer_job_recent", descending("created_at")),
        Index(
            "ix_transfer_job_requester",
            "requested_by",
            descending("created_at"),
            descending("id"),
        ),
        Index("ix_transfer_job_status", "status"),
    ]
