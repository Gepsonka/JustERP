from erp_core.definitions import Entity, Link, Quantity


class StockEntryLine(Entity):
    """Stock Entry Line: one movement of one item (issue #50). A child table
    (`is_child`): rows are written only through the parent Stock Entry's
    `lines` field, never directly, and freeze once the entry is submitted
    (the child lifecycle guard). Per-type warehouse rules (receipt needs a
    target, issue a source, transfer both and different) are enforced by
    the submit path, which reads these rows from the database.
    """

    table = "inventory.stock_entry_line"
    is_child = True

    item = Link("inventory.Item", required=True)
    qty = Quantity(label="Quantity", required=True)
    source_warehouse = Link("inventory.Warehouse")
    target_warehouse = Link("inventory.Warehouse")

    checks = {"ck_stock_entry_line_qty_positive": "qty > 0"}
