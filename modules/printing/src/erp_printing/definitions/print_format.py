from erp_core.definitions import (
    Check,
    Data,
    Entity,
    Index,
    Int,
    LongText,
    Naming,
    Select,
    Stored,
    column,
)


class PrintFormat(Entity):
    table = "printing.print_format"
    submittable = False
    people_only = True
    naming = Naming(series="PRINTF-.#####")
    title_field = "title"
    search_fields = ["title", "entity_key"]

    entity_key = Data(label="Entity", required=True, in_list_view=True, in_filter=True)
    title = Data(required=True, in_list_view=True, in_filter=True)
    template = LongText(label="Template (Jinja HTML)", required=True, column=Stored(default=""))
    header_html = LongText(label="Header HTML", default="")
    footer_html = LongText(label="Footer HTML", default="")
    paper_size = Select(
        "A3",
        "A4",
        "A5",
        "Letter",
        "Legal",
        "Custom",
        required=True,
        default="A4",
        in_list_view=True,
    )
    custom_width_mm = Int(label="Custom width (mm)")
    custom_height_mm = Int(label="Custom height (mm)")
    show_page_numbers = Check(default=True)
    header_first_page_html = LongText(label="First-page header HTML", default="")
    footer_first_page_html = LongText(label="First-page footer HTML", default="")
    show_watermark = Check(label="Show draft/cancelled watermark", default=True)
    orientation = Select(
        "portrait",
        "landscape",
        required=True,
        default="portrait",
        in_list_view=True,
    )
    margin_top_mm = Int(label="Top margin (mm)", default=15)
    margin_bottom_mm = Int(label="Bottom margin (mm)", default=15)
    margin_left_mm = Int(label="Left margin (mm)", default=15)
    margin_right_mm = Int(label="Right margin (mm)", default=15)
    is_default = Check(label="Default for entity", default=False, in_list_view=True)
    disabled = Check(default=False, in_list_view=True)
    is_system = Check(label="Module format", default=False, read_only=True, in_list_view=True)
    template_version = Int(default=1, read_only=True)

    # Which shipped format of which module this is; the title is the tenant's to change.
    shipped_key = column.Data()

    checks = {
        "ck_print_format_entity_key_length": "char_length(entity_key) BETWEEN 1 AND 300",
        "ck_print_format_title_length": "char_length(title) BETWEEN 1 AND 200",
        "ck_print_format_template_size": "octet_length(template) <= 500000",
        "ck_print_format_header_size": "octet_length(header_html) <= 100000",
        "ck_print_format_footer_size": "octet_length(footer_html) <= 100000",
        "ck_print_format_first_page_size": (
            "octet_length(header_first_page_html) <= 100000\n"
            "AND octet_length(footer_first_page_html) <= 100000\n"
        ),
        "ck_print_format_custom_dims": (
            "paper_size <> 'Custom'\n"
            "OR (\n"
            "  custom_width_mm IS NOT NULL\n"
            "  AND custom_height_mm IS NOT NULL\n"
            "  AND custom_width_mm BETWEEN 50 AND 2000\n"
            "  AND custom_height_mm BETWEEN 50 AND 2000\n"
            ")\n"
        ),
        "ck_print_format_margin_top": "margin_top_mm BETWEEN 0 AND 100",
        "ck_print_format_margin_bottom": "margin_bottom_mm BETWEEN 0 AND 100",
        "ck_print_format_margin_left": "margin_left_mm BETWEEN 0 AND 100",
        "ck_print_format_margin_right": "margin_right_mm BETWEEN 0 AND 100",
        "ck_print_format_template_version": "template_version >= 1",
    }

    indexes = [
        # One title per entity: a copy needs its own.
        Index(
            "uq_print_format_tenant_entity_title",
            "entity_key",
            "title",
            unique=True,
            where="deleted_at IS NULL",
        ),
        Index(
            "uq_print_format_one_default",
            "entity_key",
            unique=True,
            where="is_default AND deleted_at IS NULL",
        ),
        Index(
            "uq_print_format_shipped_key",
            "shipped_key",
            unique=True,
            where="shipped_key IS NOT NULL AND deleted_at IS NULL",
        ),
    ]
