---
title: Importing and exporting
sidebar_position: 4
---

Bulk data moves in and out through the same path as the API: every
imported row runs the entity's validation, permission checks, naming and
hooks exactly as if it had been typed into a form. Exports contain
only what the list would show you.

Import and export ship in the optional `import_export` module
(`standard` includes it; `minimal` has no Import or Export buttons and
no transfer endpoints). A tenant that has not enabled the module sees
neither the buttons nor the API below — both answer `404` exactly like
an unknown path.

## Who may import and export

- **Export** needs the `export` right on the record type; being able to read
  the list is not enough. If a role grants `export` only on a person's own
  records, the file holds only those.
- **Import** needs the `create` right to open the wizard, and `write` as well
  to update existing records.

A button you may not use is not shown, and the server refuses the request
behind it with `403`. Which role holds which right is in
[Permissions](../administration/permissions.md#the-roles-that-ship).

Every import and export is a job that belongs to the person who started it.
Only they and Tenant Admins can see its status, mapping, filters and file
name, run it, or download its file or error report. For everybody else the job does not exist
(`404`). Rights are checked again when an import runs and when a file is
fetched: if you lost the export right, or may no longer see a column or a
record in the file, or what it was filtered or sorted by, the download answers `404`, and the dialog offers **Export
again** to get what you may see now. A record deleted since does not close the
file, and neither does more access, such as a record somebody shares with you.
What does not count is a linked record that was only used to filter or sort and
has since changed so that a rule hides it from you.

## Exporting a list

Open any list and click **Export**. The dialog shows the columns on
screen (tick to include or drop each one), the output format (`csv` or
`xlsx`) and the filters currently applied — the export always uses the
list's current filters and ordering, so what you see is what you get. The file
shows the list as it was at one moment, also when others edit records meanwhile. Keep at
least one column ticked: a file without columns is refused.

Click **Export**, wait for the progress to finish, then **Download file**.
You find the file again under [My files](../my-files.md) until it is deleted
after 7 days.

What the export respects, automatically:

- **Record rules and ownership** — rows you cannot read are not exported.
- **Field permission levels** — fields hidden from you are not offered, and
  asking for one is refused. Internal columns, such as the tenant or the owner,
  are never exported.
- **Spreadsheet safety** — cells starting with `=`, `+`, `-`, `@`, tab or
  carriage return are prefixed with a single quote (`'=HYPERLINK(...)`),
  so spreadsheet apps never execute them as formulas. Negative numbers stay
  numbers.

A **date with a time** is written on your clock with its offset, such as
`2026-07-01T10:00:00+02:00`, so a colleague in another time zone imports the same
moment.

Limits: at most 20,000 rows per export (default 5,000); the file is kept
for 7 days.

## Importing rows

Click **Import** in any list toolbar. The wizard has four steps:

1. **Choose file** — pick a `.csv` or `.xlsx` file (at most 10 MiB,
   10,000 rows, 100 columns). CSV may be UTF-8 with or without a BOM, with
   commas, semicolons or tabs between the cells.
2. **Map columns** — match each file column to a field. The wizard
   suggests a mapping (the label in your language, the English one, or the
   field name); unmapped columns
   are skipped, and required fields without a column are flagged before
   you can continue. A preview shows the first rows with what is wrong in
   them, in your language and with the field's name on your screen.
   A choice, such as a status, is read by its name on your screen or by its
   stored value, which exports have. Yes and no are read in your language and
   in English. Under **Numbers and dates** you see how the file is read; see
   [below](#how-numbers-and-dates-are-read).
3. **Options** — create-only or update-existing (matched by a key such as
   `name` or another unique field); what to do with unknown keys and with
   errors (skip the row or stop the whole import); an all-or-nothing mode
   for small files (up to 1,000 rows) that rolls everything back if any
   row fails. The list behind the dialog shows the new rows at once.
   An **empty cell** keeps what the record has, so a file with gaps never
   erases anything. An import cannot empty a field; do that on the record.
4. **Result** — rows created, updated and failed. Failures never abort
   the summary: **Download error report** gives a CSV of the failed rows
   with the original values plus `row`, `field` and `message` columns; the
   messages are in your language.

### How numbers and dates are read

`1,234` is a thousand in one country and a bit more than one in another, and
`03.04.2026` is in April or in March. An import never guesses a single value.
It has one setting for all numbers and one for all dates:

- **Numbers are written** with a decimal comma (`1234,56`) or a decimal point
  (`1234.56`).
- **Dates are written** with the year, the day or the month first.

The wizard suggests both from the file. Only a value that can be read in one way
counts, such as `1.234,56` or `31.01.2026`. If the file has none, your language
decides. If your language would not fit, you have to choose. The table below the
settings shows a few values of each column as the file has them and as they are
read, the dates with the name of the month. If some values of a column can't be read, the table has two of them. **Check
the values before you continue**, and change the setting if they are wrong.

A value that does not fit the setting is an error of its row, with the value and
the column in the message. If it shows that the file is written in the other way,
the import does not start with this setting: other values would be stored wrong
without a word. If the file writes numbers, dates or currencies in two
ways, the wizard shows a row for each and the import does not start: correct the
file first.

| In the file                    | What the import does                                                                                                                                          |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Between thousands              | Takes a space, a no-break space, an apostrophe, and the point or comma that is not the decimal sign, but only before each three digits. `1,23,456` is refused |
| Negative numbers               | Takes `-5`, `5-` and `(5)`                                                                                                                                    |
| Currency (`1 234,56 Ft`, `€5`) | Takes it in currency fields and **drops** it; the currency of the record is its own field. Two currencies in the import are refused                           |
| Percent (`27%`)                | Takes it in percent fields, as `27`                                                                                                                           |
| Whole numbers                  | Takes decimals only if they are zeros: `1.000` is one with a decimal point, and a thousand with a decimal comma                                               |
| ISO dates (`2026-04-03`)       | Takes them with every setting                                                                                                                                 |
| Dates with a time              | Reads `2026-07-01 10:00` in your [time zone](../profile.md). One with an offset or a `Z` means exactly that moment                                            |
| Dates                          | Takes points, slashes, hyphens and spaces: `2026. 04. 03.`, `3/4/2026`. Refuses years with two digits, names of months and `20260403`                         |
| Anything else                  | Refuses it, such as `1e5`, `5,` or `12 kg`                                                                                                                    |

A **date with a time** is one of your time zone, and the preview shows it on your
clock, as it will be stored. Once a year the clocks skip an hour, and once they
repeat one. A time in the skipped hour is moved on, and in the repeated hour the
first of the two is taken. The preview says so beside the value. To get the second
one, write the offset in the file (`2026-10-25 02:30+01:00`). A **date without a
time** is the same day in every time zone.

In an **XLSX** file, cells that are numbers or dates in the spreadsheet are taken
as they are, whatever the setting; it is only for cells with text. Dates before
1 March 1900 are refused, because spreadsheet programs disagree about them.
Spreadsheets keep about fifteen digits of a number. A remainder of computing behind
them is dropped (`0.30000000000000004` is `0.3`); a number that really has more digits
keeps them.

In a **CSV** file with commas between the cells, an amount such as `1234,56` needs
quotes (`"1234,56"`). Without them it is two cells. The import refuses a row with
more cells than headings. If there is a heading for the second half, only you can
tell, so the wizard asks when two cells look like one amount.

A file that JustERP exported can be imported again without a loss, whatever the
language of the person who exported it, and also after Excel opened and saved it.

### What an import checks

The import needs the same rights as the equivalent manual edits:
creating rows needs the `create` right, updating needs `write`, and both
are checked for each row, together with field permission levels and record
rules. A row that would change a record you may not see is reported like a
row whose record does not exist. A validate hook that rejects a row rejects it
in imports too. An import runs once: starting it a second time while it runs is
refused.

Uploaded files are never evaluated as formulas and are deleted after 7 days,
error reports too. Anonymizing a person deletes every export, upload and error
report of the tenant at once, because any of them can show the person; while it
runs, imports and exports ask to try again in a moment. Of a workbook only the
sheet is read that was open when it was saved. XLSX files that are larger than
64 MiB when they are unpacked are refused, and so are those with entities in
their XML or with far more cells than an import takes. The texts of all cells
together may have as many characters, because a workbook holds a text once
however many cells show it.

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

A run takes `decimal_sign` (`","` or `"."`) and `date_order` (`"ymd"`, `"dmy"` or
`"mdy"`). **Without them** only what nobody can misread is taken: numbers like
`1234.56` and ISO dates. `1,234.56` and `1.234` are then errors of their rows.
This also holds for service accounts.

```bash
curl -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"column_mapping": {"Credit": "credit_limit"}, "decimal_sign": ",", "date_order": "ymd"}' \
  http://localhost:8000/api/v1/import_export/import/crm.Customer/<job_id>/run
```

The answer to an upload has the suggestion in `reading`, with its `source`
(`file`, `language` or `undecided`), samples and `contradictions`.
`POST .../<job_id>/preview` reads the upload again with another `column_mapping`,
`decimal_sign` or `date_order` and writes nothing.

The previous kernel paths `/api/v1/import/...` and `/api/v1/export/...`
moved under `/api/v1/import_export/...` when the feature became the
`import_export` module (issue #223).
