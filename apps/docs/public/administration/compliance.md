---
title: Data exports and anonymization
sidebar_position: 11
---

Tenant Admins answer data requests and offboard cleanly from
**Administration / Compliance**: full-tenant exports, data-subject
exports, and the anonymization wizard. Everything here is Tenant Admin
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
  list), keyset-ordered by id. Soft-deleted rows are included and marked
  by their `deleted_at` value, never dropped. `audit/change_log.ndjson`
  carries the tenant's audit rows; `attachments.ndjson` carries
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
  link refuses the replay with a 410 and the file is deleted).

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
Compliance / Subject request** exports the document, its child rows,
and the rows that link to it (one hop through the metadata link graph)
as JSON. The root loads through the single read path and linked rows
page through the list endpoint, so what you may not read reads as not
found — even for a Tenant Admin. Larger histories belong to a full
export (subject files are capped at 10 MB on purpose).

## Anonymization

The wizard replaces every `personal_data` value in scope with a
type-aware, non-reversible placeholder (fixed markers such as
`[redacted]` — never a hash of the original, so low-entropy values like
phone numbers cannot be brute-forced back), then scrubs the same values
from the `audit.change_log` diffs the version history reads from.

1. **Scope** — one document, a filtered set of one entity, or a data
   subject (the document, its child rows, the rows that link to it).
2. **Preview** — dry-run counts per entity and field, plus the typed
   confirmation. The preview changes nothing and binds the execute:
   data created after the preview aborts it with a 409.
3. **Execute** — type the shown phrase exactly. Irreversible: no
   soft-delete, no undo.

Submitted documents and ledger entries are otherwise immutable, and the
anonymization path is the ONLY exception: a transaction-local setting
the immutable triggers honour solely for `personal_data` columns. Every
other column — ledger amounts included — stays immutable during the
run, and every execution appends an `anonymization_log` row (who,
when, scope, entity, counts, field names — never values) that the
anonymization itself cannot touch.

Attachments are deleted only when the scope explicitly asks. What
anonymization does **not** touch: notification deliveries, print-job
snapshots and rendered PDFs, outbox event payloads, comment and
free-text bodies, and pending uploads — review those by hand when a
data subject asks.
