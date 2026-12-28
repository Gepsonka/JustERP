from erp_core.definitions import (
    Check,
    Columns,
    Data,
    Entity,
    FormView,
    Index,
    ListView,
    Naming,
    Section,
    Select,
    expression,
)


class TaxCategory(Entity):
    """Hungary Tax Category (issue #63): a statutory treatment plus the reason
    printed/stored on documents. Seeded rows are marked is_system so a
    provider can tell the standard data from tenant additions.
    """

    table = "tax_hu.tax_category"
    people_only = False  # a scope may open it to programs
    naming = Naming(series="TAXCAT-.#####")
    title_field = "name"
    search_fields = ["name", "code"]

    code = Data(required=True, in_list_view=True, in_filter=True)
    treatment = Select(
        "vat",
        "exempt",
        "reverse_charge",
        "intra_eu",
        "export",
        required=True,
        default="vat",
        in_list_view=True,
        in_filter=True,
    )
    exemption_reason = Data(
        help=(
            "Printed on the invoice as written here. Leave empty on a seeded category for the"
            " standard text in the language of the invoice"
        ),
    )
    active = Check(default=True, in_list_view=True)
    is_system = Check(
        label="Seeded",
        read_only=True,
        description="True for the rows this pack seeds on install",
    )

    indexes = [Index("ux_tax_category_code", expression("lower(code)"), unique=True)]


class TaxCategoryForm(FormView):
    entity = TaxCategory

    sec_category = Section(
        TaxCategory.code,
        TaxCategory.treatment,
        TaxCategory.exemption_reason,
        TaxCategory.active,
        TaxCategory.is_system,
        columns=2,
    )


class TaxCategoryList(ListView):
    entity = TaxCategory

    tbl_tax_categories = Columns(
        "name", TaxCategory.code, TaxCategory.treatment, TaxCategory.active
    )
