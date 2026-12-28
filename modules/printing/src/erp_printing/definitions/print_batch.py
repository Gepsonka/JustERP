from erp_core.definitions import Index, Table, column, descending

from .print_job import FAILURES


# What it prints is pinned in `printing.print_input` until it ends, so the worker
# renders what the caller was allowed to see and the row keeps no values.
class PrintBatch(Table):
    """Many documents or a list as one file, with progress; only its own API reads it."""

    table = "printing.print_batch"
    document = True

    entity_key = column.Data(required=True)
    format_id = column.Link("printing.PrintFormat", on_delete="cascade")
    format_version = column.Int(default=1)
    mode = column.Select("combined", "zip", "list", default="combined")
    status = column.Select("queued", "rendering", "done", "failed", default="queued")
    total = column.Int(default=0)
    done_count = column.Int(default=0)
    document_ids = column.UuidList(required=True)  # of `entity_key`
    shown_fields = column.Json(default=[])  # no values: the file needs a right to each
    list_columns = column.Json(default=[])
    result_key = column.Data()
    result_size = column.Int()
    result_mime = column.Data()
    error = column.Select(*FAILURES)
    finished_at = column.DateTime()
    files_gone_at = column.DateTime()  # as on a print job
    requested_by = column.Uuid()

    checks = {
        "ck_print_batch_entity_key_length": "char_length(entity_key) BETWEEN 1 AND 300",
        "ck_print_batch_format_version": "format_version >= 1",
        "ck_print_batch_total": "total >= 0",
        "ck_print_batch_done_count": "done_count >= 0",
        "ck_print_batch_shown_fields_array": "jsonb_typeof(shown_fields) = 'array'",
        "ck_print_batch_list_columns_array": "jsonb_typeof(list_columns) = 'array'",
        "ck_print_batch_result_key_length": (
            "result_key IS NULL OR char_length(result_key) BETWEEN 1 AND 500"
        ),
        "ck_print_batch_result_size": "result_size IS NULL OR result_size >= 0",
        "ck_print_batch_result_mime_length": (
            "result_mime IS NULL OR char_length(result_mime) BETWEEN 1 AND 100"
        ),
    }

    indexes = [
        Index(
            "ix_print_batch_requester",
            "requested_by",
            descending("created_at"),
            descending("id"),
        ),
        Index("ix_print_batch_tenant_status", "status", where="deleted_at IS NULL"),
    ]
