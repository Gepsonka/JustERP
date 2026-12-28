from erp_core.definitions import (
    Columns,
    Date,
    Entity,
    FormView,
    ListView,
    Naming,
    Rows,
    Section,
    Select,
    Tab,
    Text,
    descending,
)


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


class StockEntryForm(FormView):
    """The `lines` table field carries the movement rows; they freeze once the entry is
    submitted.
    """

    entity = StockEntry

    tab_details = Tab("Details")
    sec_main = Section(StockEntry.entry_type, StockEntry.posting_date, columns=2)
    sec_lines = Section(StockEntry.lines, label="Lines")
    sec_notes = Section(StockEntry.remarks, label="Notes")


class StockEntryList(ListView):
    entity = StockEntry

    tbl_stock_entries = Columns(
        StockEntry.entry_type, StockEntry.posting_date, sort=descending("modified_at")
    )
