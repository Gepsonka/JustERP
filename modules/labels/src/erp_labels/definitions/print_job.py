from erp_core.definitions import Index, Table, column


# One row per print: the queue entry while it waits, the log entry afterwards.
# `pinned` holds the values the requester was allowed to read, so the worker
# needs no permissions of its own; it is emptied when the job ends.
class PrintJob(Table):
    """Label print jobs and their log; only the module's own API reads it."""

    table = "labels.print_job"
    document = True

    requested_by = column.Uuid(required=True)
    entity_key = column.Data(required=True)
    document_ids = column.UuidList(required=True)  # of `entity_key`

    # What the file shows, to check again on download: entity -> ids and fields.
    sources = column.Json(default={})
    template_key = column.Data(required=True)
    template_title = column.Data(required=True)
    stock_title = column.Data(required=True)
    format = column.Select("pdf", "zpl", required=True)
    dpi = column.Int()
    label_count = column.Int(required=True)
    status = column.Select("queued", "rendering", "done", "failed", default="queued")
    pinned = column.Json(default={})
    error = column.Text()
    result_key = column.Data()
    result_size = column.Int()
    finished_at = column.DateTime()

    checks = {
        "ck_print_job_label_count": "label_count >= 1",
        "ck_print_job_dpi": "dpi IS NULL OR dpi IN (203, 300)",
    }

    indexes = [Index("ix_print_job_created", "created_at")]
