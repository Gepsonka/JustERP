from erp_core.definitions import Table, column


# One row per open below-reorder breach. The reorder job adds it when it emits
# `inventory.stock.below_reorder` and deletes it when the balance recovers, so
# each breach emits exactly one event.
class ReorderState(Table):
    """Open below-reorder breaches; the reorder job's memory, not a document."""

    table = "inventory.reorder_state"
    primary_key = ["item_id", "warehouse_id"]

    # Only a note about the pair: it goes with the item or the warehouse.
    item_id = column.Link("inventory.Item", required=True, on_delete="cascade")
    warehouse_id = column.Link("inventory.Warehouse", required=True, on_delete="cascade")
    bin_qty = column.Quantity(required=True)
    reorder_level = column.Quantity(required=True)
    detected_at = column.DateTime(required=True)
