from erp_core.definitions import (
    Columns,
    Entity,
    Index,
    Ledger,
    Link,
    ListView,
    Quantity,
    descending,
)


class StockLedgerEntry(Entity):
    """Stock Ledger Entry: the append-only stock ledger (issue #50,
    ARCHITECTURE.md §20, `apps/docs/public/authoring/ledgers.md`). One row
    per posting, never updated or deleted — corrections append reversals.
    Rows are written only by `erp_core.ledger.post_entries` from the Stock
    Entry submit path, never by the generic API (which refuses ledger
    writes with a 400); reads stay open so auditors can list and inspect
    entries. `inventory.Bin` is the generated `<table>_balance` cache of
    this ledger, keyed by (warehouse, item) and summing qty.
    """

    table = "inventory.stock_ledger_entry"
    ledger = Ledger(dimensions=["warehouse", "item"], amounts=["qty"], allow_negative=False)

    warehouse = Link("inventory.Warehouse", required=True, in_list_view=True, in_filter=True)
    item = Link("inventory.Item", required=True, in_list_view=True, in_filter=True)
    qty = Quantity(label="Quantity", required=True, in_list_view=True)

    indexes = [Index("ix_stock_ledger_entry_dims", "warehouse", "item")]


class StockLedgerEntryList(ListView):
    """The append-only ledger for auditors. No form view — entries are posted by submitting a
    Stock Entry and reversed by cancelling it, never edited.
    """

    entity = StockLedgerEntry

    tbl_stock_ledger = Columns(
        StockLedgerEntry.warehouse,
        StockLedgerEntry.item,
        StockLedgerEntry.qty,
        sort=descending("modified_at"),
    )
