from erp_core.definitions import (
    Columns,
    Data,
    Entity,
    Index,
    Int,
    ListView,
    Naming,
    Select,
    Stored,
    column,
    descending,
    expression,
)

# Why a print failed. Only these reasons: the text of an exception can quote the
# document, and the row stays for ever.
FAILURES = [
    "template_error",
    "too_heavy",
    "out_of_memory",
    "crashed",
    "unavailable",
    "no_file",
    "expired",
]


class PrintJob(Entity):
    table = "printing.print_job"
    submittable = False
    people_only = True
    naming = Naming(series="PRINTJOB-.#####")
    title_field = "name"
    search_fields = ["name", "entity_key"]

    entity_key = Data(label="Entity", required=True, in_list_view=True, in_filter=True)

    # Who-printed-what is sensitive (issue #274): members read only their own
    # jobs, and the identifying and diagnostic fields sit at permlevel 1,
    # granted to Tenant Admin only. The document is no link: `entity_key` names
    # its entity.
    document_id = Data(
        label="Document ID",
        required=True,
        read_only=True,
        permlevel=1,
        column=Stored(type="uuid"),
    )
    document_version = Int(read_only=True, permlevel=1, column=Stored(default=1))
    format_version = Int(
        label="Template version",
        read_only=True,
        permlevel=1,
        column=Stored(default=1),
    )
    status = Select(
        "queued",
        "rendering",
        "done",
        "failed",
        default="queued",
        read_only=True,
        in_list_view=True,
        in_filter=True,
    )
    error = Select(
        *FAILURES,
        read_only=True,
        permlevel=1,
    )

    # Who printed what is for the printing API only: it shows a job to the person
    # who asked for it and to Tenant Admins. The values to print wait in
    # `printing.print_input` until the job ends.
    format_id = column.Link("printing.PrintFormat", required=True)
    shown_fields = column.Json(default=[])  # no values: the file needs a right to each
    requested_by = column.Uuid()
    pdf_key = column.Data()
    pdf_size = column.Int()
    finished_at = column.DateTime()
    files_gone_at = column.DateTime()  # failed: the storage holds nothing of it any more

    checks = {
        "ck_print_job_entity_key_length": "char_length(entity_key) BETWEEN 1 AND 300",
        "ck_print_job_document_version": "document_version >= 1",
        "ck_print_job_format_version": "format_version >= 1",
        "ck_print_job_shown_fields_array": "jsonb_typeof(shown_fields) = 'array'",
        "ck_print_job_pdf_key_length": "pdf_key IS NULL OR char_length(pdf_key) BETWEEN 1 AND 500",
        "ck_print_job_pdf_size": "pdf_size IS NULL OR pdf_size >= 0",
    }

    indexes = [
        Index("ix_print_job_requester", "requested_by", descending("created_at"), descending("id")),
        # A repeated request of one person reuses the live job; after a failure, or
        # when the person may read other fields by now, it starts a new one.
        Index(
            "uq_print_job_idempotent",
            "entity_key",
            "document_id",
            "format_id",
            "document_version",
            "format_version",
            "requested_by",
            expression("md5(shown_fields::TEXT)"),
            unique=True,
            where="status IN ('queued', 'rendering', 'done') AND deleted_at IS NULL",
        ),
    ]


class PrintJobList(ListView):
    """Read-only status rows, one per render request. Jobs are created through the render
    endpoint, never by hand.
    """

    entity = PrintJob

    tbl_print_jobs = Columns(
        "name", PrintJob.entity_key, PrintJob.status, sort=descending("modified_at")
    )
