---
title: Reporting
sidebar_position: 6
---

Reporting is an optional module: enable `reporting` per tenant under
**Administration / Modules** (see [Managing modules](modules.md)).
Without it there is no report table, route, job, entity or dashboard
anywhere in the build.

## Roles

Tenant Admins read, write, create, delete and export reports and
dashboards. Runs are written by the module only: the person who started one and
Tenant Admins can read it, nobody can change it. A report as a **file** (CSV or XLSX) needs the `export`
right on every record type it shows, linked record types included; without it the
viewer has no download buttons and the server answers `403`. For a query
report these are the record types its `reads` list names. The right is
checked when the file is asked for, when the worker makes it and when it is
fetched. The file remembers what it shows, so editing the saved report later
does not open it again. A file belongs to the person who asked for it. Members with a read grant may run what they may
read — the report's own rows are always what the _caller_ may read, so
a narrow role sees narrow rows. `Allowed roles` on a report or
dashboard narrows who may run it; document sharing (`Share`) opens
individual reports to named users. For query reports the roles list
is load-bearing: field permission levels do not apply to query
reports (record rules do), so only list roles that may see every
column the SQL selects. A saved query report with an empty roles list
runs for Tenant Admins only.

Report and dashboard _rows_ stay listable through the generic API by
anyone with the read grant (that is how sharing pickers and the
dashboard layout find them); what `Allowed roles` gates is execution —
running and rendering widgets. The query catalog
(`GET /reports/query`) additionally hides unrunnable reports
entirely.

## Storage and bounds

Finished exports live in S3-compatible storage under the tenant prefix.
Without `S3_ENDPOINT_URL`/`S3_BUCKET` the `reporting.export` feature
reports itself unavailable: exports fail with a clear error instead of
piling up. Files are deleted after 7 days by a job that runs every ten minutes;
a deletion the storage refuses is logged and tried again after the others. The run stays in the list as
`expired`, without its filters and definition. What a run was made with never
reaches the change history, so nothing of it stays after that. All of this goes
on while the module is switched off.

Server-side bounds apply to every run: at most 1000 table rows, 50
groups (each with a line per currency), 100 currencies, 5000 query rows and 25000 export rows, with a 10-second
statement timeout. Long reports and exports run as worker jobs
(`reporting.export_requested` on the default queue); a completion
notice goes through the notifications module when it is installed and
is skipped otherwise; PDF export is rejected at enqueue until it is
wired (follow-up).
