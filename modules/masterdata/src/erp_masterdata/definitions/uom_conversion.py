from erp_core.definitions import (
    Columns,
    Decimal,
    Entity,
    FormView,
    Index,
    Link,
    ListView,
    Naming,
    Section,
    Tab,
    descending,
)


class UomConversion(Entity):
    table = "masterdata.uom_conversion"
    label = "UOM Conversion"
    submittable = False
    people_only = False  # a scope may open it to programs
    naming = Naming(series="UOMC-.#####")

    from_uom = Link(
        "masterdata.Uom",
        label="From unit",
        required=True,
        in_list_view=True,
        in_filter=True,
    )
    to_uom = Link(
        "masterdata.Uom",
        label="To unit",
        required=True,
        in_list_view=True,
        in_filter=True,
    )
    factor = Decimal(required=True, in_list_view=True)

    checks = {
        "ck_uom_conversion_positive": "factor > 0",
        "ck_uom_conversion_pair": "from_uom <> to_uom",
    }

    indexes = [
        # One direction per pair: the service derives the inverse.
        Index(
            "uq_uom_conversion_pair",
            "from_uom",
            "to_uom",
            unique=True,
            where="deleted_at IS NULL",
        ),
    ]


class UomConversionForm(FormView):
    entity = UomConversion

    tab_details = Tab("Details")
    sec_main = Section(
        UomConversion.from_uom, UomConversion.to_uom, UomConversion.factor, columns=2
    )


class UomConversionList(ListView):
    entity = UomConversion

    tbl_uom_conversions = Columns(
        UomConversion.from_uom,
        UomConversion.to_uom,
        UomConversion.factor,
        sort=descending("modified_at"),
    )
