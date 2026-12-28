from erp_core.definitions import Columns, Entity, Link, ListView, Quantity, descending


class Bin(Entity):
    """Bin: the read-only balance cache of the stock ledger (issue #50,
    ARCHITECTURE.md §20: "Never store a balance you cannot rebuild"). Its
    table is the generated `<entry table>_balance` cache that
    `erp_core.ledger.post_entries` and `ledger.rebuild_balances` maintain;
    nothing else ever writes it. Every grant on this entity is read-only
    (permissions.yaml), so the generic API can list and inspect balances
    but never change one — drift is repaired by the rebuild, not by edits.
    """

    table = "inventory.stock_ledger_entry_balance"
    submittable = False

    warehouse = Link("inventory.Warehouse", read_only=True, in_list_view=True, in_filter=True)
    item = Link("inventory.Item", read_only=True, in_list_view=True, in_filter=True)
    qty = Quantity(label="Quantity", read_only=True, in_list_view=True)


class BinList(ListView):
    """The read-only stock balance cache. No form view — balances are rebuilt from the ledger,
    never edited.
    """

    entity = Bin

    tbl_bins = Columns(Bin.warehouse, Bin.item, Bin.qty, sort=descending("modified_at"))
