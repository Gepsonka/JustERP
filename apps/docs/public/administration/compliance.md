---
title: Data exports and anonymization
sidebar_position: 11
---

Tenant Admins answer data requests and offboard cleanly from the
**Administration** menu: **Data exports** (full-tenant exports),
**Subject request** (data-subject exports) and **Anonymization** (the
wizard). Everything here is Tenant Admin
only — the API answers 403 otherwise. The Tenant Admin role _is_ the
explicit compliance permission: it is checked by name on every route and
recorded on every job and run, and it cannot be delegated to a lesser
role. Exports and anonymization runs are additionally requester-only: a
Tenant Admin sees, downloads and deletes only their own jobs, never a
colleague's (another tenant's jobs read as missing entirely).

## Full tenant export

A full export is the GDPR access path and the hosted offboarding path:
one ZIP per export with one NDJSON file per entity table (parents and
child tables each get their own file), the audit trail, attachment
metadata plus the stored blobs, and a manifest.

- **Contents.** Every row of every table of the modules enabled for the
  tenant (kernel entities plus enabled modules — never a hardcoded
  list — minus the deliberately excluded tables named in the manifest
  and on the [module page](../modules/compliance.md)), keyset-ordered
  by id. Soft-deleted rows are included and marked by their
  `deleted_at` value, never dropped. `audit/change_log.ndjson` carries
  the tenant's audit rows (same exclusions apply); `attachments.ndjson` carries
  finalized-attachment metadata (never storage keys) with the blobs
  under `attachments/files/`.
- **Customizations.** `meta/config-as-code.json` holds tenant
  customizations (custom fields, layouts, themes, workflows, string
  overrides) in the config-as-code format — only when the
  config-as-code module is enabled for the tenant, otherwise absent.
- **Integrity.** `manifest.json` records the tenant, the creation time,
  the JustERP version, the module list and versions, per-entity row
  counts and the SHA-256 of every file; `README.txt` describes the
  format. Verify with `sha256sum` of each extracted file against its
  entry.
- **Running it.** Create the export, then run it: the tenant's reads
  stream inside your own tenant scope in keyset-paged chunks, with
  progress on the job row and cancellation between files. The finished
  ZIP lands in tenant-namespaced storage; download links are
  short-lived (15 minutes) and optionally one-time-use (a forwarded
  link refuses the replay with a 409, while the file stays until
  retention — so an already-issued presigned URL keeps working for its
  15 minutes). Heavy bursts answer 503 + `Retry-After` instead of
  queueing: retry after the indicated seconds.

## Retention and offboarding

Export files are deleted after the retention window (**7 days** by
default, set per export at creation) by a daily scheduled job; deleting
an export in the UI removes the file now while the job row stays as the
audit trail.

Offboarding a hosted tenant is an export plus a delete: run the full
export, verify the manifest hashes, hand the ZIP over through the
short-lived link, then delete the file and decommission the tenant. The
export contains everything the tenant's modules stored — correctness
and isolation matter more than speed, so large tenants export in one
slower pass rather than a partial one.

## Data-subject export

For one record (typically a User or Contact): **Administration /
Subject request** exports the document, its child rows,
and the rows that link to it (one hop through the metadata link graph)
as JSON. The root loads through the single read path and linked rows
page through the list endpoint, so what you may not read reads as not
found — even for a Tenant Admin. This is checked when the export is ordered
(a 404, and nothing is queued) and again when it is made. Child rows come from tenant-scoped raw SQL
(like the full export): field permission levels apply to the root
document and to the linked rows, but not to children; rows of a table
the document hides from you are left out. `deleted_fields` lists the values
these records still hold of deleted custom fields, by record type, record and
field name. The answers that the API keeps for repeated requests are left out:
they are copies of records, made in the last 7 days, and the records themselves are in the
export. Larger histories
belong to a full export (subject files are capped at 10 MB on purpose
— see [Tuning](#tuning) for the cap and its hard backstop).

## Anonymization

The wizard replaces every `personal_data` value in scope with a
type-aware, non-reversible placeholder (fixed markers such as
`[redacted]` — never a hash of the original, so low-entropy values like
phone numbers cannot be brute-forced back), then scrubs the same values
from the `audit.change_log` diffs the version history reads from.

1. **Scope** — one document, a filtered set of one entity, or a data
   subject (the document and the records that link to it). The rows in the
   tables of every document in scope always belong to the run: the preview
   counts them, and the confirmation includes them.
2. **Preview** — dry-run counts per entity and field, the number and
   title of the record for a document or subject scope, plus the typed
   confirmation. The preview changes nothing and binds the execute:
   data created after the preview aborts it with a 409. Changing anything
   about the scope discards the preview. If the
   answer to an execute is lost, the page asks for the run's status.
3. **Execute** — type the shown phrase exactly. The request carries the
   confirmed `scope`, and one that is not the previewed run's is refused
   with a 409. Irreversible: no soft-delete, no undo.

Values of **deleted custom fields** go too, from every record and child row in
scope and from their history, whether they were personal or not: nobody can tell
any more, and a new field of the same name would show them again. This includes
history from before a field of that name was added again. The preview gives the
fields and the number of values, and the result what was removed.

The history of a document also shows rows that somebody removed from it. Their
personal values go as well, although there is no row left to count; the result has
the number of history entries in `removed_rows_scrubbed`.

Submitted documents and ledger entries are otherwise immutable, and the
anonymization path is the ONLY exception: a transaction-local setting
the kernel's immutability write hooks honour solely for `personal_data`
fields and the values of deleted custom fields. Every
other column — ledger amounts included — stays immutable during the
run, and every execution appends an `anonymization_log` row (who,
when, scope, entity, counts, field names — never values) that the
anonymization itself cannot touch.

With the Print Formats module enabled, the run also ends every print of the
tenant that has no file yet, because it would still show the old values; a
print of another document can show the person too. Whoever asked for one reads
that it was stopped, and prints again. Whoever asks for a print while the run is
still working is told so, and tries again shortly. The run can take up to half a minute
longer when a file is just being stored.

Waiting label prints end the same way when the Label printing module is enabled.

With Importing and exporting or Reporting enabled, the run also deletes every
export, uploaded import file, error report and report file of the tenant, for
the same reason. Whoever still needs one exports again. The files of a module
that is switched off stay until it is switched on again, and are deleted then.
The wizard says so before the start and names such a module there and in the result.

The API keeps the **answers to requests that may be repeated** for 7 days (see
[Idempotency](../api/conventions.md#idempotency)); the web app and other programs use
them when a connection breaks. The run empties every such answer that holds a
record in scope, whoever sent the request, also if it holds other records. A
request that is repeated later is not carried out a second time. It is told that it went
through and which record it made. The comments on a record in scope stay (see
below), but their copies in such answers go too.

The run also empties every other copy that JustERP keeps of the records in scope:

- the events about them, and the errors of event handlers, which can quote them,
- webhook deliveries and what the receiver answered. Those already sent are with the
  receiver: ask them to delete the data,
- notifications and emails about them,
- **saved list filters** that lead to a record in scope, whoever saved them. A condition
  leads there if it finds the record by an erased value and finds no other record
  of that type: "city = Budapest" stays while somebody else lives there. It is compared as
  the list compares it, so parts of a value (`%Kovács Anna%`) and `1250` for `1250.00`
  count too. The name of a filter is compared by whole words: "Call Anna Kovács" goes,
  "Annual contracts" stays when an Ann is erased. When in doubt the filter is deleted, and
  the result says how many were.

A run waits for a webhook delivery or an email that is just being sent, about 10 seconds
at most.

An error can quote any record, so every run empties the errors of all handlers that gave
up in this company. Copies made before an update to the version that introduced this name
fewer records: of an older event the run finds the record it is about, but not others it
quotes, and older webhook deliveries, notifications and archived queue messages are not found.

The rows stay, so that you can still see when there was an event, a delivery or a
message, and about which record. A webhook delivery without its content cannot be
repeated.

The name of an opportunity counts as personal, because a converted lead gives it the
name of the person; so does the name of a supplier, who may be a sole trader. A run
replaces both.

If a run fails, it keeps only what kind of error it was. Whoever started it has the
message in the answer.

If the run covers only rows of a document, the document counts as changed too. A
form that somebody opened before the run can then no longer be saved, because it
would put the old rows back; the person has to reload it.

Attachments are deleted only when the scope explicitly asks. Scopes
must not filter on personal data (the preview refuses personal filter
fields): select the subject or the entity, never `email = ...`. They are the
last step of a run, because a deleted file cannot be brought back. If a run
fails, nothing else has changed: preview and execute it again.

What anonymization does **not** touch — these are real copies of
personal data, review them by hand when a data subject asks:

- earlier compliance exports until retention deletes them (the S3 ZIP
  and the inline `export_job.result_data` payload),
- audit rows outside the executed scope (only in-scope documents are
  scrubbed),
- the customer's name, address and tax number on invoices: an invoice stores its
  own copy, which the retention rules for accounting documents cover. Drafts
  are included in this, so delete or edit them,
- comment and free-text bodies (no field flag can mark prose),
- the log output of the server: an error of a module can quote a record there,
- rendered PDFs in the file storage: a finished print shows the person as
  they were. What a print shows is kept nowhere else, and prints that wait are
  ended by the run,
- rendered label files,
- pending uploads,
- soft-deleted rows: the scope only sees live documents, so personal
  data in soft-deleted rows is out of scope — hard-delete (or restore
  and re-run) when a request covers them.

## Tuning

Every cap reads a `COMPLIANCE_*` environment variable (documented
default applies when unset or unparseable):

| Variable                                 | Default      | Meaning                                                                                                                                                                                                                                                                            |
| ---------------------------------------- | ------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `COMPLIANCE_DEFAULT_RETENTION_DAYS`      | `7`          | Export file retention; overridable per export at creation.                                                                                                                                                                                                                         |
| `COMPLIANCE_DOWNLOAD_URL_TTL_SECONDS`    | `900`        | Presigned download URL lifetime (15 minutes).                                                                                                                                                                                                                                      |
| `COMPLIANCE_MAX_CONCURRENT_REQUESTS`     | `8`          | Heavy compliance requests served at once per process; overflow answers 503 + `Retry-After: 5`.                                                                                                                                                                                     |
| `COMPLIANCE_SUBJECT_INLINE_MAX_BYTES`    | `10485760`   | Largest data-subject payload; larger histories are refused with a 400. Must stay at or below the `result_data` SQL CHECK (10 MB, `0001_init.sql`), which is the non-configurable backstop: above it every subject export would fail at the database instead of with a clear error. |
| `COMPLIANCE_MAX_ATTACHMENT_BYTES`        | `524288000`  | Largest single attachment blob streamed into an export (500 MB); larger blobs are listed as skipped.                                                                                                                                                                               |
| `COMPLIANCE_MAX_EXPORT_BYTES`            | `4294967296` | Hard ceiling for one export ZIP (4 GB).                                                                                                                                                                                                                                            |
| `COMPLIANCE_EXPORT_CHUNK_ROWS`           | `500`        | Rows per keyset page while streaming.                                                                                                                                                                                                                                              |
| `COMPLIANCE_SCOPE_PAGE_ROWS`             | `200`        | Rows per page while resolving anonymization scopes.                                                                                                                                                                                                                                |
| `COMPLIANCE_SIDE_POOL_MAX_SIZE`          | `8`          | Bookkeeping-channel pool size (never the request pool).                                                                                                                                                                                                                            |
| `COMPLIANCE_SIDE_POOL_ACQUIRE_TIMEOUT_S` | `10`         | Fail-fast timeout for a bookkeeping connection (503 on exhaustion).                                                                                                                                                                                                                |
| `COMPLIANCE_STREAM_CHUNK_BYTES`          | `65536`      | S3 streaming read size.                                                                                                                                                                                                                                                            |
| `COMPLIANCE_EXTRA_TABLE_PAGE_ROWS`       | `100000`     | Rows fetched at once from small non-id tables.                                                                                                                                                                                                                                     |
| `COMPLIANCE_PREVIEW_TTL_MINUTES`         | `30`         | Anonymization preview token lifetime.                                                                                                                                                                                                                                              |
