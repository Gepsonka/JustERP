from erp_core.definitions import (
    Check,
    Columns,
    Data,
    Decimal,
    Entity,
    FormView,
    Int,
    ListView,
    Naming,
    Section,
    Select,
)


class LabelStock(Entity):
    """Label stock (issue #90): the physical labels, as measured with a ruler. A
    roll feeds a label printer; a sheet is a page with a grid of labels. The
    `validate` hook (erp_labels.store) checks that the grid fits the page.
    """

    table = "labels.label_stock"
    submittable = False
    people_only = True
    naming = Naming(series="LST-.#####")
    title_field = "title"
    search_fields = ["name", "title"]

    title = Data(required=True, unique=True, in_list_view=True, in_filter=True)
    kind = Select("roll", "sheet", required=True, default="roll", in_list_view=True, in_filter=True)
    width_mm = Decimal(label="Label width (mm)", required=True, in_list_view=True)
    height_mm = Decimal(label="Label height (mm)", required=True, in_list_view=True)
    columns = Int(label="Labels side by side", required=True, default=1, in_list_view=True)
    orientation = Select(
        "portrait",
        "landscape",
        required=True,
        default="portrait",
        help="Landscape turns the print by 90 degrees, for labels that are read sideways",
    )
    gap_mm = Decimal(label="Gap between labels (mm)", default=3, depends_on='doc.kind == "roll"')
    page_size = Select(
        "A4",
        "Letter",
        label="Sheet size",
        default="A4",
        depends_on='doc.kind == "sheet"',
    )
    rows = Int(default=1, depends_on='doc.kind == "sheet"')
    margin_top_mm = Decimal(label="Top margin (mm)", default=0, depends_on='doc.kind == "sheet"')
    margin_left_mm = Decimal(label="Left margin (mm)", default=0, depends_on='doc.kind == "sheet"')
    pitch_x_mm = Decimal(
        label="Horizontal pitch (mm)",
        default=0,
        depends_on='doc.kind == "sheet"',
        help="From the left edge of a label to the left edge of the next one",
    )
    pitch_y_mm = Decimal(
        label="Vertical pitch (mm)",
        default=0,
        depends_on='doc.kind == "sheet"',
        help="From the top edge of a label to the top edge of the next one",
    )
    disabled = Check(default=False, in_filter=True, help="Not offered when printing")

    checks = {
        "ck_label_stock_title_length": "char_length(title) BETWEEN 1 AND 200",
        "ck_label_stock_size": "width_mm > 0 AND height_mm > 0",
        "ck_label_stock_grid": "columns >= 1 AND rows >= 1",
    }


class LabelStockForm(FormView):
    """The module's widget for this field draws the roll or sheet below it."""

    entity = LabelStock

    s_label = Section(
        LabelStock.title,
        LabelStock.kind,
        LabelStock.width_mm,
        LabelStock.height_mm,
        LabelStock.disabled,
        label="Label",
        columns=2,
    )
    s_layout = Section(
        LabelStock.columns,
        LabelStock.gap_mm,
        LabelStock.rows,
        LabelStock.page_size,
        LabelStock.margin_left_mm,
        LabelStock.margin_top_mm,
        LabelStock.pitch_x_mm,
        LabelStock.pitch_y_mm,
        label="Roll or sheet",
        columns=2,
    )
    s_direction = Section(LabelStock.orientation, label="Print direction and layout", columns=1)


class LabelStockList(ListView):
    entity = LabelStock

    tbl_label_stock = Columns(
        LabelStock.title,
        LabelStock.kind,
        LabelStock.width_mm,
        LabelStock.height_mm,
        LabelStock.columns,
        sort=LabelStock.title,
    )
