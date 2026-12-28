from erp_core.definitions import (
    Check,
    Columns,
    Data,
    Entity,
    FormView,
    ListView,
    Naming,
    Quantity,
    Section,
    Tab,
    Text,
    descending,
)


class Item(Entity):
    """Item: stock or service master record (issue #50). Tenant-scoped like
    every inventory entity; `item_code` is the business key (unique per
    tenant). `uom` stays a plain text code: the optional masterdata module
    is only a `uses` feature dependency (ARCHITECTURE.md §9.12), so a link
    field must not target it — the submit path validates the code against
    `masterdata.Uom` only when that module is enabled, and skips otherwise.
    """

    table = "inventory.item"
    submittable = False
    naming = Naming(series="ITEM-.#####")
    title_field = "item_name"
    search_fields = ["item_code", "item_name"]

    item_code = Data(required=True, unique=True, in_list_view=True, in_filter=True)
    item_name = Data(required=True, in_list_view=True)
    description_ = Text()
    uom = Data(label="UOM", in_list_view=True, in_filter=True)
    is_stock_item = Check(label="Stock item", default=True, in_list_view=True, in_filter=True)
    reorder_level = Quantity(in_list_view=True)
    reorder_qty = Quantity(label="Reorder quantity")
    disabled = Check(default=False, in_list_view=True, in_filter=True)


class ItemForm(FormView):
    entity = Item

    tab_details = Tab("Details")
    sec_main = Section(
        Item.item_code,
        Item.item_name,
        Item.uom,
        Item.is_stock_item,
        Item.reorder_level,
        Item.reorder_qty,
        Item.disabled,
        columns=2,
    )
    sec_notes = Section(Item.description_, label="Notes")


class ItemList(ListView):
    entity = Item

    tbl_items = Columns(
        Item.item_code,
        Item.item_name,
        Item.uom,
        Item.is_stock_item,
        Item.reorder_level,
        Item.disabled,
        sort=descending("modified_at"),
    )
