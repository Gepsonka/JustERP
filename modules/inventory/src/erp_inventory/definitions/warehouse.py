from erp_core.definitions import Check, Data, Entity, Link, Naming


class Warehouse(Entity):
    """Warehouse: where stock lives (issue #50). Tenant-scoped; the name is
    the business key (unique per tenant). `parent_warehouse` builds a
    warehouse tree (cycles are refused by the write path); `company` is an
    optional link to the kernel's `core.Company` — every module may rely
    on the kernel (ARCHITECTURE.md §9.11).
    """

    table = "inventory.warehouse"
    submittable = False
    naming = Naming(series="WH-.#####")
    title_field = "warehouse_name"
    search_fields = ["warehouse_name"]

    warehouse_name = Data(required=True, unique=True, in_list_view=True, in_filter=True)
    parent_warehouse = Link("inventory.Warehouse", in_list_view=True)
    company = Link("core.Company")
    disabled = Check(default=False, in_list_view=True, in_filter=True)
