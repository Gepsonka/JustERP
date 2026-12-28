from erp_core.definitions import Index, Table, column


class PrintLog(Table):
    """Who printed or emailed which document; the printing API shows it to Tenant Admins."""

    table = "printing.print_log"
    document = True

    entity_key = column.Data(required=True)
    document_id = column.Uuid()  # any entity: `entity_key` names it
    format_id = column.Uuid()  # no link: the log outlives the format
    format_version = column.Int(default=1)
    output_kind = column.Select("pdf", "html", "email", default="pdf")
    requested_by = column.Uuid()

    checks = {
        "ck_print_log_entity_key_length": "char_length(entity_key) BETWEEN 1 AND 300",
        "ck_print_log_format_version": "format_version >= 1",
    }

    indexes = [
        Index("ix_print_log_tenant_entity", "entity_key", where="deleted_at IS NULL"),
        Index("ix_print_log_tenant_requested", "requested_by", where="deleted_at IS NULL"),
    ]
