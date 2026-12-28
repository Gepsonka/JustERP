from erp_core.definitions import Date, Entity, Naming, Rows, Select, Text


class StockEntry(Entity):
    """Stock Entry: the submittable stock document (issue #50, ARCHITECTURE.md
    §20). Submitting posts one `inventory.StockLedgerEntry` row per line
    through `erp_core.ledger.post_entries` in the same transaction (receipt
    +qty to the target, issue -qty from the source, transfer both
    atomically); cancelling appends reversals via `reverse_entries`. The
    per-type warehouse rules live in the submit path (`erp_inventory`), so
    drafts may hold anything the write model allows but only valid
    documents ever post.
    """

    table = "inventory.stock_entry"
    submittable = True
    naming = Naming(series="STE-.YYYY.-.#####")
    search_fields = ["name", "remarks"]

    entry_type = Select(
        "Receipt",
        "Issue",
        "Transfer",
        required=True,
        in_list_view=True,
        in_filter=True,
    )
    posting_date = Date(required=True, in_list_view=True, in_filter=True)
    remarks = Text()
    lines = Rows("inventory.StockEntryLine")
