---
title: Working with documents
sidebar_position: 3
---

A **document** is one record: one customer, one company. Every document
type works the same way — the fields differ, the mechanics do not.

## Lists

Open a record type from the sidebar or the Home tiles to see its list:

- **Search and filters.** Text fields get a search box (matches anywhere
  in the value); select fields such as status get a dropdown including an
  **All** option. A date gets a calendar and shows the records of that
  day, for a date with a time the day in your time zone. Only fields the module marks as filterable can be
  filtered.
- **Sorting.** Click a column header to sort by it; click again to reverse.
  Custom (tenant-added) columns cannot be sorted. Each list has a default
  sort (for example customers sort by most recently modified).
- **Paging.** Lists load 20 records at a time — **Previous** and **Next**
  move through pages, with a **Showing N records** count.
- **Selecting rows.** Tick the checkboxes to select records; a bar shows
  how many are selected and offers **Clear**. Clicking a row (or pressing
  `Enter` on it) opens that record.
- **Empty lists.** A list with no records says **No … records found** and
  offers a **New** button to create the first one.
- **Import and Export.** The toolbar shows **Import** if you may create
  these records and **Export** if you hold the export right on them; see
  [Importing and exporting](modules/import-export.md). Exports contain only
  what the list shows you; imports run the same validation and hooks as
  manual edits.

Record names are assigned automatically (for example `CUST-00001`) — see
[Record names and history](administration/naming-and-audit.md).

## Boards and calendars

Some record types offer more than the list. When they do, a switcher
above the records offers **List**, **Kanban**, and **Calendar** — only
the views the record type really has. Your last choice is remembered
per record type, and the address bar reflects it (`/app/Customer?view=kanban`),
so a board or month view can be bookmarked and shared.

### Kanban boards

A board groups records into columns by a status-like field (for example
customer status). Each column loads its own page of cards with **Load more**
at the bottom; the card shows the record name, a few key fields, and
status badges.

- **Move a card with the mouse** by dragging it onto another column.
- **Move a card with the keyboard** by opening its **Move to** menu and
  choosing the target column — every move is announced to screen readers.
- A move saves through the normal record update: if someone else changed
  the record first, the banner **This record was changed by someone else.**
  appears and the card snaps back — reload, then move it again.
- Clicking a card title opens the record form.
- Without the write right, or when the grouping field is read-only, cards
  cannot be dragged and the **Move to** menu is hidden.
- On a narrow phone screen the board scrolls horizontally, one column per
  snap.

### Calendars

A calendar shows records with a date on month, week, and day views. The
**Today** button jumps back to the current date; on a narrow phone screen
the month collapses into an agenda list of days that have events.

- Clicking an event opens its record form.
- Clicking an empty day (the **+** on a month cell, or **Add event**)
  opens a new record with that date already filled in.
- Record types without a date field have no calendar view.

## Creating and editing a record

Every list has a **New** button in its header; the command palette offers
the same action as **Section / New …** (for example “Sales / New
Customer”), and an empty list offers its own **New** button. The header
button is always shown; without the create right, the form is read-only and
says so. A blank form opens with the module's defaults already filled in.
The exception is a small set of fields marked `server_default` in metadata
(for example invoice currency and tax country): they stay blank so the
tenant's country pack and settings choose the effective value, and the
request omits them until you type one explicitly. Change the fields and choose **Save**. A **Saved** toast confirms the
write; if something is wrong the form shows the server message next to the
offending field.

A **date with a time** is shown in your time zone, and a date alone is a day that
no time zone moves. See [Dates and times](#dates-and-times).

**To empty a field**, delete its text, or choose the **×** beside a date, a time
or a link. A list of choices has **No value** at the top. With the keyboard,
press `Backspace` or `Delete` on a closed date, choice or link; for a date with a
time, `Tab` to the **×**. The field stays empty after you save: its default does
not come back. A field marked with an asterisk (*) needs a value: it has no **×** and no
**No value**. You may leave it blank on a new record if it has a default. If you
delete its text on a saved one, the server says beside the field that it needs a
value. Some fields
are filled again on purpose, such as the exchange rate of a purchase order.

Fields marked read-only are shown but cannot be changed, and so are fields above
your permission level. You can still go to them with `Tab`, and select and copy
their text.

If you may read a record but not change it, the whole form is like that, and a line above
it says why. When you lose the right while you are typing, what you typed stays
in the form, so that you can copy it. The line says _It is not known yet whether
you can change this_ when the server has not answered; the form asks again by
itself, and opens as soon as it knows.

Link fields — references to another record, such as a comment's
target document — offer search-as-you-type so you pick an existing record
instead of typing an id.

### Rows

Orders, invoices and other documents have rows. You can enter them without
the mouse. In the item column, type a part of the name; `Tab` takes the
match and goes on to the next cell.

You never have to wait for the search: keep typing, and the item is filled in
as soon as it is found. Type the whole item code, or the beginning of a word of
the name. If it is not clear which item you mean, your text stays in the cell
and the cell is marked. Open it to choose, or press `Esc` to get the old item
back. Clicking or tapping elsewhere keeps your text too, but never takes the
match that is highlighted in the list: use `Tab`, `Enter` or a click on it for
that. **Save** waits for searches that still run, and does not save while a
cell is marked. While it waits, **Discard** calls it off.

| Key                    | What it does                                            |
| ---------------------- | ------------------------------------------------------- |
| `Tab`, `Shift+Tab`     | next or previous cell                                   |
| `Enter`                | next row; in the last row, a new one                    |
| `↑`, `↓`               | same column, one row up or down                         |
| `Esc`                  | undo what you typed in the cell; leave a new, empty row |
| `Alt+Enter`            | open the row with all its fields                        |
| `Ctrl+D` (Mac: `⌘D`)   | duplicate the row                                       |
| `Alt+↑`, `Alt+↓`       | move the row                                            |
| `Ctrl+Shift+Backspace` | remove the row                                          |
| `Shift+F10`            | menu with all of these                                  |

With the mouse, use the `⋯` menu at the end of a row, or drag its number to
move it. A new row that you leave empty is not saved. The totals are right
below the rows and update when you save.

If a cell is missing or wrong, **Save** takes you to it and says what to
change.

### Dates and times

A date with a time is one moment, the same for everybody. You see and type it on
the clock of your time zone, in forms, lists, rows, the calendar, the activity,
reports, files, prints and e-mails; a colleague in another time zone sees their
own time for it. Your time zone is the one in your [profile](./profile.md), else
your company's, else the one of your device. It also decides which day "today"
is, for example the date on a new invoice.

A date without a time, such as a due date, is a day. It is the same day for
everybody.

When the clocks go forward, an hour is missing. If you type a time in it, it moves
on by that hour, and a note below the field says so (02:30 becomes 03:30). When
they go back, an hour comes twice. A time you type is the first of the two, the
note says which one it is, and a time shown elsewhere has its offset behind it:
"02:30 (UTC+1)". To get the second one, type a later time first, such as 03:30,
and then change the hour to 02.

### The conflict banner

If someone else changes the record while you are editing it, saving shows
the banner **This record was changed by someone else.** Reload the record
to see their version, then re-apply your change and save again. Your input
is never silently overwritten.

Every content change moves the record's version — including changes made
by related documents (receiving goods completes the purchase order) — so
after creating a record, always use the version from the create response
for the next write. A draft whose totals are computed server-side may
already be at version 2 straight after creation.

## The Activity panel

Every record has an activity timeline beside the form (collapse it with the
panel toggle; your choice is remembered):

- One entry per event: created, updated, and — for document types that
  support it — submitted, cancelled, amended, deleted, plus system entries
  and comments.
- A changed row names its table and the values that changed, in the same
  words and formats as the form.
- Each entry shows who acted and when (relative age, exact time on hover).
- **Comment** at the top of the panel to discuss the record. Type `@` to
  mention a colleague — a picker lists matching people; arrow keys, `Tab`
  or `Enter` select, `Esc` closes. Typing an email address never triggers
  the picker.
- You can edit your own comments; a comment can be deleted by its author
  or a Tenant Admin, leaving a **This comment was deleted** tombstone so
  the timeline stays honest.
- Long timelines page with **Load older**; if loading fails, **Retry**
  tries again.

## Draft, submit, cancel, amend

Some document types move through a lifecycle: a **Draft** is editable,
**Submit** posts it (it becomes read-only except for fields the document
type explicitly leaves editable), **Cancel** reverses a submitted
document, and **Amend** creates a corrected draft copy of a cancelled
document. Customers and Companies save directly and stay editable; order,
delivery and receipt style documents use the lifecycle.

- **State badge.** The form header shows the document state — _Draft_,
  _Submitted_ or _Cancelled_ — next to any approval-flow stage. The
  badge refreshes with every action, so it never goes stale. (An
  "amended from" link back to the cancelled original is planned.)
- **Submit.** The primary action on a saved draft, shown only when the
  document's metadata grants you the submit right. A confirmation dialog
  states what submitting will post; unsaved changes are saved first as
  one explicit step. While the form has validation errors, Submit stays
  disabled with the reason.
- **Cancel.** Offered on submitted documents with the cancel right,
  behind a destructive confirmation. A reason is optional and is stored
  as a comment with the record. Unsaved changes are saved first here too.
- **Approval-flow actions**, such as _Approve_, also save unsaved
  changes first. If saving fails, the action does not run.
- **Amend.** Offered on cancelled documents with the create right; it
  creates the amended draft and opens it. The cancelled original stays
  read-only.
- **Read-only presentation.** Submitted and cancelled documents render
  read-only except the fields the document type allows to change after
  submit, and a line above the form says so. The server re-checks every action, so anything the metadata
  cannot promise (record rules, shares) is refused with a message when
  clicked instead of showing.
- **Conflicts.** If someone else changed the record first, the action
  changes nothing and the banner **This record was changed by someone
  else.** appears — reload, then try again. A failed network request
  keeps your edits and offers **Retry** with the same action, so it
  replays instead of duplicating.

## Deleting a record

You can delete a record that nothing refers to. If other records link to it, the
delete is refused with **other records still link to it**: a supplier with
purchase orders, an item with stock entries or an account with postings stays, so
that no document ever points at something that is gone. Delete or change the
linking records first, or disable the record if it has a setting for that.

A linking record may be one you do not see in its list: one that was cancelled and
deleted, or one of an app that is switched off, still counts.

## Approval workflows

Some document types move through an approval flow instead of a single
submit step — for example Draft → Pending Approval → Approved (or
Rejected, Cancelled). The stages and the rules differ per document type,
but the mechanics are the same everywhere:

- **State badge.** The header shows the current stage (for example
  _Pending Approval_), styled by the module. The list shows the same
  badge in a State column.
- **Transition buttons.** Below Save, the form offers one button per
  step you may take now — only your allowed steps show. They replace
  **Submit**, and **Cancel** if the flow has a cancelled stage. Steps that need
  a comment open a small dialog first; the comment is stored with the
  record.
- **Amend.** An amended draft starts at the first stage and needs its
  approvals again.
- **Locked fields.** A stage can lock the whole record, for everyone or for all
  but some roles. Every field is then read-only, and a line above the form says
  why (_Read-only in Pending Approval._). A stage can also lock single fields,
  for example the total while it is under approval: those say it themselves, and
  the rest stays open. The server enforces the same rule.
- **Conflicts.** If someone else changed the record meanwhile, the
  banner asks you to reload first — the same as for Save.

## Attachments

Record types that enable attachments show an **Attachments** section
on the form, and some fields accept files directly (a row of many files,
or a single picture). Uploading, downloading, and deleting a file need
the same right as editing the record — someone who cannot read the
record cannot fetch its files either.

- **Attach a file** with the file input or by dragging files onto the
  drop zone. The upload goes straight to file storage; a progress state
  shows while it uploads and an error message appears if it fails.
- **Download** a file with its **Download** link. Files always download
  as attachments — they never open inside the app — so a malicious file
  cannot run as the app.
- **Remove** a file with **Remove** and confirm. Removing a file from a
  field saves with the record; removing it from the Attachments section
  deletes it immediately. Deleted files are kept for 30 days before
  they are purged for good.

Limits: one file may be at most 25 MB. Documents and spreadsheets,
PDFs, archives, plain text, CSV, and PNG/JPEG/GIF/WebP images are
accepted (picture fields accept only the raster image types); anything
else is refused at upload. Download links expire after 15 minutes —
bookmark the record, not the link.
