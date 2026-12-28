from erp_core.definitions import Index, Table, column, descending


# Full exports are ZIP files in S3; a data-subject export is small enough to
# stay on the row. The daily retention job deletes expired files.
class ExportJob(Table):
    """One tenant data export, its progress and its download; only Tenant Admins reach it."""

    table = "compliance.export_job"

    kind = column.Select("full", "subject", required=True)
    status = column.Select(
        "queued",
        "running",
        "done",
        "failed",
        "cancelled",
        "expired",
        default="queued",
    )
    requested_by = column.Uuid(required=True)
    params = column.Json(default={})
    total_entities = column.Int(default=0)
    done_entities = column.Int(default=0)
    row_counts = column.Json(default={})
    manifest = column.Json()
    storage_key = column.Data()
    result_data = column.Binary()
    result_name = column.Data()
    file_size = column.Int()
    file_sha256 = column.Data()
    download_count = column.Int(default=0)
    max_downloads = column.Int()
    cancel_requested = column.Check()
    error = column.Text()
    expires_at = column.DateTime(required=True)
    created_at = column.DateTime(required=True)
    updated_at = column.DateTime(required=True)
    finished_at = column.DateTime()

    checks = {
        "ck_export_job_params_object": "jsonb_typeof(params) = 'object'",
        "ck_export_job_row_counts_object": "jsonb_typeof(row_counts) = 'object'",
        "ck_export_job_manifest_object": "manifest IS NULL OR jsonb_typeof(manifest) = 'object'",
        "ck_export_job_total_entities_nonnegative": "total_entities >= 0",
        "ck_export_job_done_entities_nonnegative": "done_entities >= 0",
        "ck_export_job_result_size": (
            "result_data IS NULL OR octet_length(result_data) <= 10 * 1024 * 1024"
        ),
        "ck_export_job_file_size_nonnegative": "file_size IS NULL OR file_size >= 0",
        "ck_export_job_download_count_nonnegative": "download_count >= 0",
        "ck_export_job_max_downloads_positive": "max_downloads IS NULL OR max_downloads >= 1",
    }

    indexes = [Index("ix_export_job_tenant_status", "status", descending("created_at"))]
