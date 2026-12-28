from erp_core.definitions import Index, Table, column


class PrintFormatVersion(Table):
    """An unchangeable copy of a print format per change; a print uses the one it recorded."""

    table = "printing.print_format_version"
    document = True

    format_id = column.Link("printing.PrintFormat", required=True, on_delete="cascade")
    version_number = column.Int(default=1)
    entity_key = column.Data(required=True)
    title = column.Data(required=True)
    template = column.LongText(default="")
    header_html = column.LongText(default="")
    footer_html = column.LongText(default="")
    header_first_page_html = column.LongText(default="")
    footer_first_page_html = column.LongText(default="")
    paper_size = column.Data(default="A4")
    orientation = column.Data(default="portrait")
    margin_top_mm = column.Int(default=15)
    margin_bottom_mm = column.Int(default=15)
    margin_left_mm = column.Int(default=15)
    margin_right_mm = column.Int(default=15)
    custom_width_mm = column.Int()
    custom_height_mm = column.Int()
    show_page_numbers = column.Check(default=True)
    show_watermark = column.Check(default=True)

    checks = {
        "ck_print_format_version_number": "version_number >= 1",
        "ck_print_format_version_entity_key_length": "char_length(entity_key) BETWEEN 1 AND 300",
        "ck_print_format_version_title_length": "char_length(title) BETWEEN 1 AND 200",
        "ck_print_format_version_template_size": "octet_length(template) <= 500000",
    }

    indexes = [
        Index(
            "uq_print_format_version_format_version",
            "format_id",
            "version_number",
            unique=True,
            where="deleted_at IS NULL",
        ),
        Index("ix_print_format_version_lookup", "format_id", "version_number"),
    ]
