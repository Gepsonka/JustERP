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
  **All** option. Only fields the module marks as filterable can be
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
  offers a button to create the first one.

Record names are assigned automatically (for example `CUST-00001`) — see
[Record names and history](administration/naming-and-audit.md).

## Creating and editing a record

Choose **New …** from the command palette or the button on an empty list
to open a blank form; defaults declared by the module are already filled
in. Change the fields and choose **Save**. A **Saved** toast confirms the
write; if something is wrong the form shows the server message next to the
offending field.

Fields you cannot edit (read-only or computed values) never appear as
inputs. Link fields — references to another record, such as a comment's
target document — offer search-as-you-type so you pick an existing record
instead of typing an id.

### The conflict banner

If someone else changes the record while you are editing it, saving shows
the banner **This record was changed by someone else.** Reload the record
to see their version, then re-apply your change and save again. Your input
is never silently overwritten.

## The Activity panel

Every record has an activity timeline beside the form (collapse it with the
panel toggle; your choice is remembered):

- One entry per event: created, updated, and — for document types that
  support it — submitted, cancelled, amended, deleted, plus system entries
  and comments.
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

Some document types in an ERP move through a lifecycle (draft → submitted
→ cancelled, with amendments creating a corrected copy). None of the record
types shipped in this build use that lifecycle yet — Customers and
Companies are saved directly and stay editable. Lifecycle actions will be
documented here when the first submittable document type ships; see
[What is not available yet](not-available-yet.md).

## Attachments

There is no file attachment on records in this build. See
[What is not available yet](not-available-yet.md).
