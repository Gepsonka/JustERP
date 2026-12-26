---
title: Importing and exporting
sidebar_position: 4
---

Bulk data moves in and out through the same path as the API: every
imported row runs the entity's validation, permission checks, naming and
hooks exactly as if it had been typed into a form. Exports contain
exactly what the list would show you — no more.

Import and export ship in the optional `import_export` module
(`standard` includes it; `minimal` has no Import or Export buttons and
no transfer endpoints). A tenant that has not enabled the module sees
neither the buttons nor the API below — both answer `404` exactly like
an unknown path.

## Exporting a list

Open any list and click **Export**. The dialog shows the columns on
screen (tick to include or drop each one), the output format (`csv` or
`xlsx`) and the filters currently applied — the export always uses the
list's current filters and ordering, so what you see is what you get.

Click **Export**, wait for the progress to finish, then **Download file**.
The download link expires after 7 days.

What the export respects, automatically:

- **Record rules and ownership** — rows you cannot read are not exported.
- **Field permission levels** — fields hidden from you are left out, and
  the export fails closed rather than leaking them.
- **Spreadsheet safety** — cells starting with `=`, `+`, `-`, `@`, tab or
  carriage return are prefixed with a single quote (`'=HYPERLINK(...)`),
  so spreadsheet apps never execute them as formulas.

Limits: at most 20,000 rows per export (default 5,000); the file is kept
for 7 days and only you (and tenant admins) can download it — another
user's download link returns `404`.

## Importing rows

Click **Import** in any list toolbar. The wizard has four steps:

1. **Choose file** — pick a `.csv` or `.xlsx` file (at most 10 MiB,
   10,000 rows, 100 columns). CSV may be UTF-8 with or without a BOM;
   delimiters are sniffed from comma, semicolon and tab.
2. **Map columns** — match each file column to a field. The wizard
   suggests a mapping (label first, then field name); unmapped columns
   are skipped, and required fields without a column are flagged before
   you can continue. A preview shows the first rows with per-row
   validation messages.
3. **Options** — create-only or update-existing (matched by a key such as
   `name` or another unique field); what to do with unknown keys and with
   errors (skip the row or stop the whole import); an all-or-nothing mode
   for small files (up to 1,000 rows) that rolls everything back if any
   row fails.
   An **empty cell** keeps what the record has, so a file with gaps never
   erases anything. An import cannot empty a field; do that on the record.
4. **Result** — rows created, updated and failed. Failures never abort
   the summary: **Download error report** gives a CSV of the failed rows
   with the original values plus `row`, `field` and `message` columns.

The import needs the same rights as the equivalent manual edits:
creating rows needs the `create` right, updating needs `write`. A
validate hook that rejects a row rejects it in imports too.

Uploaded files are never evaluated as formulas and never kept longer
than the job needs them. XLSX files are unpacked with a 64 MiB
uncompressed cap, so hostile "zip bomb" files are rejected before they
can use memory.

## API

The same flow is available over HTTP (multipart `file` field for the
upload, JSON for the run/export calls):

```bash
curl -H "Authorization: Bearer $TOKEN" -F file=@customers.csv \
  http://localhost:8000/api/v1/import_export/import/crm.Customer
curl -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"column_mapping": {"Customer name": "customer_name"}, "mode": "create"}' \
  http://localhost:8000/api/v1/import_export/import/crm.Customer/<job_id>/run
curl -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"columns": ["customer_name", "email"], "format": "csv"}' \
  http://localhost:8000/api/v1/import_export/export/crm.Customer
```

The previous kernel paths `/api/v1/import/...` and `/api/v1/export/...`
moved under `/api/v1/import_export/...` when the feature became the
`import_export` module (issue #223).
