from erp_core.definitions import (
    Check,
    Columns,
    Data,
    Entity,
    FormView,
    ListView,
    Naming,
    Section,
    Select,
    Tab,
    descending,
)


class Uom(Entity):
    table = "masterdata.uom"
    label = "Unit of Measure"
    submittable = False
    people_only = False  # a scope may open it to programs
    naming = Naming(series="UOM-.#####")
    title_field = "symbol"
    search_fields = ["uom_name", "symbol"]

    uom_name = Data(label="Unit name", required=True, in_list_view=True, in_filter=True)
    symbol = Data(required=True, unique=True, in_list_view=True, in_filter=True)
    category = Select(
        "Count",
        "Mass",
        "Volume",
        "Length",
        "Time",
        required=True,
        in_list_view=True,
        in_filter=True,
    )
    active = Check(default=True, in_list_view=True, in_filter=True)


class UomForm(FormView):
    entity = Uom

    tab_details = Tab("Details")
    sec_main = Section(Uom.uom_name, Uom.symbol, Uom.category, Uom.active, columns=2)


class UomList(ListView):
    entity = Uom

    tbl_uoms = Columns(
        Uom.uom_name, Uom.symbol, Uom.category, Uom.active, sort=descending("modified_at")
    )
