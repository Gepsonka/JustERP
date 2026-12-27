---
title: Reporting
sidebar_position: 5
---

The reporting module (`reporting`) turns the records you can already
read into tables, charts and files — with your permissions applied
every time. Open **Reporting / Reports** for saved reports and the
query catalog, **Reporting / Dashboards** for dashboards. Reports never
carry their own access rules: everything a report shows is what _you_
may read, exactly as in the list view (record rules, permission levels
and hidden fields all apply — except field permission levels on query
reports, where the author's `allowed_roles` list is the gate).

## Saved reports

A saved report belongs to one entity and is either a **builder**
report (a no-code definition) or a **query** report (a pointer at a
module-shipped parameterized query, see
[Authoring query reports](../authoring/query-reports.md)). Reports are
tenant-owned and shareable like any record; **Allowed roles** narrows
who may run the report without ever widening the rows it returns.

## The report builder

Pick an entity, then choose:

- **Fields** — readable columns, including one-level link fields such
  as `customer.customer_name`, also through a link field you added
  yourself. Rows hidden on the linked side come back empty, exactly as
  if you could not read them.
- **Filters** — the same filter language as the list (including tree
  filters), compiled the same way: a filter on a field you cannot
  read is refused with a 400 exactly as in the list view, and hidden
  values never render. Filters and sorts reach fields of linked documents
  over one or two links (on a delivery note, `sales_order.customer.customer_name`).
- **Group by** plus **measures** — `count`, `sum`, `avg`, `min` and
  `max` over the visible rows (dates bucket by day, week, month or
  year).
- **Sort** and **limit**. Without a limit the screen shows the first 200
  records and a file has all of them, up to 25,000. With one, the screen
  shows at most 1,000. A statement may take 10 seconds.

Fields of a linked document can't be grouped by or measured: group by the
link itself. A link that can point at different types of documents (a
dynamic link) can't be followed. The builder refuses such a definition and
names the field.

**Preview** runs the definition live with your permissions; **Save**
stores it as a `reporting.Report` row you can re-run and share.

## Running reports

The viewer shows the table plus a **table / chart toggle** (bar, line,
pie) and a **number card** for single totals. Every chart ships with
its data table, so screen readers and exports get the same numbers.
The file of a grouped report has a row per group and a column per measure
(`count`, `sum(total)`), as the table on the screen.

- **Many groups.** The file has all of them, up to 25,000. The screen shows 50
  and adds up the others in a last row **Other**: the older ones of a report by
  date, else the ones with the smallest first measure. A line chart
  doesn't draw **Other**, because it is no point in time: a sentence under the
  title says how many records that are, and the chart's data and total include them.
  A group without a value has a dash in the chart's data.
- **Long tables.** A table that ends at its limit says so ("200 of 260 records"),
  on the screen, after the export and in the completion notice.
- **Amounts** are exact on the screen and in a file. A spreadsheet keeps 15
  digits of a number, so an amount with more of them is a text in an XLSX file
  and isn't added up there. Averages are rounded to 15 digits, but never to less than cents.
- A group without any amount has an empty average, minimum and maximum, and a sum of 0.
- **Not set**, **Other**, weeks and months are in your language, and so are the
  choices of a select field such as a status. A table of records and a list
  export show the stored value of such a field.

For query reports a parameter form renders from the declared types
before the run.

## Long reports and exports

Small runs answer inline within the server-side row caps, and every
export (CSV, XLSX) becomes a **job**: the viewer polls its status
while the worker renders the file into storage, then downloads it
from a link that works for five minutes. You find it again under
[My files](../my-files.md). Only the requester (or a Tenant Admin) can
download a finished run; everyone else reads the id as not found.
The file is deleted after 7 days. It also stops being available when the person
loses a right to something it shows (a report grouped by a link shows the names of the linked records), or to linked records and fields it was filtered or sorted by, when the saved report is deleted or closed
to them, and when a person is anonymized (every report file of the tenant goes
then). More access doesn't close it, and neither does a record that changed so
that a rule now hides it from the person: the file keeps no list of its records. Run the export again to get what you may see now. PDF export is rejected when
enqueued in this slice (wiring it to the printing module is a
follow-up).

A run that cannot be finished says so: after three failed attempts, or when no
worker took it within 30 minutes, it is **failed**. A report that asks for something
you may not see any more, that no longer fits the records, or that takes too long
fails at once. You read the reason in your language; what went wrong inside the
system is only in the server's log.

A completion notice is sent through the notifications module when it is
installed (template `file_ready`, in the person's language); without it the run still works, only the notice is skipped.
Results are never cached across viewers: a shared dashboard shows each
viewer only the rows they may read.

## Dashboards

A dashboard is a titled layout of widgets. Each widget binds a saved
report (or a query report, or an ad-hoc definition) to a number card
or a chart, and renders from a live run with the _viewer's_
permissions. Widgets edit in place: reorder them, remove them, and the
layout saves back to the `reporting.Dashboard` row. A widget whose
source you cannot read fails on its own card without hiding the other
widgets.
