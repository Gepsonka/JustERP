from erp_core.definitions import Check, Date, Entity, Link, Naming, Rows, Text


class JournalEntry(Entity):
    """Journal Entry: the manual voucher (issue #59, ARCHITECTURE.md §20).
    Submitting posts one `accounting.GLEntry` row per line through
    `erp_core.ledger.post_entries` in the same transaction (balanced:
    total debits must equal total credits, refused otherwise); cancelling
    appends reversals via `reverse_entries`. The per-line account rules
    (leaf accounts only, exactly one side non-zero, no disabled accounts)
    live in the submit path, so drafts may hold anything the write model
    allows but only balanced documents ever post.
    """

    table = "accounting.journal_entry"
    submittable = True
    naming = Naming(series="JV-.YYYY.-.#####")
    search_fields = ["name", "remarks"]

    posting_date = Date(required=True, in_list_view=True, in_filter=True)
    fiscal_year = Link("accounting.FiscalYear", in_list_view=True, in_filter=True)
    remarks = Text()
    is_closing_entry = Check(
        label="Closing entry",
        default=False,
        read_only=True,
        in_list_view=True,
        in_filter=True,
    )
    lines = Rows("accounting.JournalEntryLine")
