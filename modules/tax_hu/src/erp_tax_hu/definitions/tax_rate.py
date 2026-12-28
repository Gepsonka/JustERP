from erp_core.definitions import (
    Check,
    Columns,
    Data,
    Date,
    Entity,
    FormView,
    Index,
    Link,
    ListView,
    Naming,
    Percent,
    Section,
    Stored,
    descending,
)


class TaxRate(Entity):
    """Hungary Tax Rate (issue #63): a percentage valid from a date. A rate
    change closes the old row and inserts a new one; documents dated in the
    old range keep their rate, so history is never rewritten.
    """

    table = "tax_hu.tax_rate"
    people_only = False  # a scope may open it to programs
    naming = Naming(series="TAXRATE-.#####")
    title_field = "name"
    search_fields = ["name", "code"]

    code = Data(required=True, in_list_view=True, in_filter=True)
    category = Link(
        "tax_hu.TaxCategory",
        label="Tax category",
        required=True,
        in_list_view=True,
        in_filter=True,
    )
    rate = Percent(label="Rate %", required=True, in_list_view=True, column=Stored(default=0))
    valid_from = Date(required=True, in_list_view=True, in_filter=True)
    valid_to = Date(in_list_view=True, in_filter=True, description="Empty means open-ended")
    active = Check(default=True, in_list_view=True)
    is_system = Check(
        label="Seeded",
        read_only=True,
        description="True for the rows this pack seeds on install",
    )

    checks = {
        "ck_tax_rate_value": "rate >= 0 AND rate <= 100",
        "ck_tax_rate_validity": "valid_to IS NULL OR valid_to >= valid_from",
    }

    indexes = [
        # A rate change closes the old row and adds one with the next start date.
        Index("ux_tax_rate_code_valid_from", "code", "valid_from", unique=True),
        Index(
            "ix_tax_rate_lookup",
            "category",
            descending("valid_from"),
            where="active AND deleted_at IS NULL",
        ),
    ]


class TaxRateForm(FormView):
    entity = TaxRate

    sec_rate = Section(
        TaxRate.code,
        TaxRate.category,
        TaxRate.rate,
        TaxRate.valid_from,
        TaxRate.valid_to,
        TaxRate.active,
        TaxRate.is_system,
        columns=2,
    )


class TaxRateList(ListView):
    entity = TaxRate

    tbl_tax_rates = Columns(
        "name", TaxRate.code, TaxRate.rate, TaxRate.valid_from, TaxRate.valid_to, TaxRate.active
    )
