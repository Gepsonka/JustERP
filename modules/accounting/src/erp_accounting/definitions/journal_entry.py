from erp_core.definitions import (
    Check,
    Columns,
    Date,
    Entity,
    FormView,
    Link,
    ListView,
    Naming,
    Rows,
    Section,
    Tab,
    Text,
    descending,
)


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


class JournalEntryForm(FormView):
    """The `lines` table field carries the balanced debit/credit legs; they freeze once the
    entry is submitted.
    """

    entity = JournalEntry

    tab_details = Tab("Details")
    sec_main = Section(
        JournalEntry.posting_date,
        JournalEntry.fiscal_year,
        JournalEntry.is_closing_entry,
        columns=2,
    )
    sec_lines = Section(JournalEntry.lines, label="Lines")
    sec_notes = Section(JournalEntry.remarks, label="Notes")


class JournalEntryList(ListView):
    entity = JournalEntry

    tbl_journal_entries = Columns(
        JournalEntry.posting_date,
        JournalEntry.is_closing_entry,
        JournalEntry.remarks,
        sort=descending(JournalEntry.posting_date),
    )
