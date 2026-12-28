# Module API changelogs (issue #221)

One section per module with routes. Each module's snapshot
(`modules/<name>.json`) carries `info.version` and `x-module-version`
from the manifest `version`: a PR that makes a breaking change to a
module's paths (see `tools/ci/openapi_diff.py --target module:<name>`
for the classifier) must bump that manifest version and add an entry
under that module's section, or the `openapi-contract` CI scope fails.
The kernel contract (`kernel.v1.json`, `../CHANGELOG.md`) never moves
for a module change.

## accounting (`0.1.0`)

Stable prefix `/api/v1/accounting` (plus the `/api/v1/m/accounting` mount).

- Statement files need the export right (issue #492): the three CSV downloads
  answer `403` without `export` on `accounting.GLEntry`, and the statements
  gain the additive `can_export`, which says whether the caller holds it.

- Statement column labels (issue #64): `StatementPeriodResponse` gains
  additive `label_code` (`as_of`/`date`/`range`) and `label_args` (ISO
  dates), so the web renders a localized header instead of printing the
  backend's English data label. Existing `label`/dates are unchanged.

- Financial statements (issue #62): 7 additive paths under
  `/statements` — trial balance with opening/movement/closing columns
  and a separate operating `period_net`, profit and loss, balance sheet
  with current and prior unclosed earnings, paged ledger drill-down
  (`exclude_closing`, `statement_amount`) and one plain CSV export per
  statement. The existing `/trial_balance` and `/balance` paths are
  unchanged. All statement routes require read on `accounting.GLEntry`.

## invoicing (`0.1.0`)

Stable prefix `/api/v1/invoicing` (plus the `/api/v1/m/invoicing` mount).

- Routes that can be repeated (issue #421): the four `make-invoice` routes take an additive
  `Idempotency-Key` header. The same key and body get the first answer again,
  with `Idempotent-Replay: true`, and nothing is done twice; the same key with
  another body is a `422`.

- Base currency in force (issue #443): the additive path
  `GET /api/v1/invoicing/base-currency` returns the currency, where it comes
  from (`settings`, `company`, `country_pack` or `default`), the company, and
  whether the ledger has entries. It requires read on
  `invoicing.InvoiceSettings`.

- Baseline (issue #60): 4 conversion paths — make a Sales Invoice from
  a submitted Sales Order or Delivery Note and a Purchase Invoice from
  a submitted Purchase Order or Purchase Receipt, with optional partial
  line selections and an exchange-rate override.

## payments (`0.2.0`)

Stable prefix `/api/v1/payments` (plus the `/api/v1/m/payments` mount).

- Correcting a statement (issue #590), additive: `POST /statements/import` takes
  `replaces`, the statement that is deleted with its lines for the file to take its
  place (`404` if it is gone, `409` while a line of it has a payment). The answer
  gains `lines_with_payment` and `read_as`. Deleting a `payments.BankStatement`
  deletes its lines too; it was refused while it had any. A file with commas
  between the cells that may have cut the amounts in two is a `400`. Deleting a
  `payments.BankStatementLine` is a `409` while a payment created from it stands,
  and so is amending a cancelled payment whose line is gone, paid again or matched
  with another payment. `fingerprint` of `payments.BankStatementLine` is read-only: a
  write that names it is a `400`.

- Statement files as written (issue #546). Breaking:
  `POST /statements/import` takes `decimal_sign` (`,` or `.`) and `date_order`
  (`ymd`, `dmy` or `mdy`) in place of `decimal_separator`,
  `thousands_separator` and `date_format`. Without them the values of the file
  must prove how it is written; a file that leaves it open is a `400`. `delimiter` is found in the file when it is left out, and a
  row with more cells than the header is a `400`.

- Routes that can be repeated (issue #421): `register-payment` and `create-payment` of a statement line take an additive
  `Idempotency-Key` header. The same key and body get the first answer again,
  with `Idempotent-Replay: true`, and nothing is done twice; the same key with
  another body is a `422`.

## purchasing (`0.2.0`)

Stable prefix `/api/v1/purchasing` (plus the `/api/v1/m/purchasing`
mount).

- Routes that can be repeated (issue #421): `make-receipt` takes an additive
  `Idempotency-Key` header. The same key and body get the first answer again,
  with `Idempotent-Replay: true`, and nothing is done twice; the same key with
  another body is a `422`.

- `make-receipt` version (issue #290): the `MadeRef` pointers in
  `POST /orders/{id}/make-receipt` now carry the document `version` for
  the next write, so callers submit the drafted receipt without a
  re-read. Breaking by the classifier (a newly required property):
  clients that validate the response shape strictly must accept the new
  field.

## compliance (`0.1.0`)

Stable prefix `/api/v1/compliance` (plus the `/api/v1/m/compliance`
mount).

- Rows and filters (issues #599, #568): a preview for a document or an entity counts the
  rows of its tables under their own entity, like one for a subject, and `total_rows`
  and the confirmation include them. The result gains `removed_rows_scrubbed` and
  `saved_filters_deleted`. No path or schema changed.

- Confirmed scope (issue #468): `POST .../anonymizations/execute` takes
  `scope`, what the person confirmed, and answers 409 without it or when it
  is not the previewed run's. The preview answer gains `record` (id, number
  and title of the one record named; not stored), and so does the answer of
  a subject export's `POST .../exports/{job_id}/run`.

- Baseline (issue #71): 13 paths — Tenant Admin-only full and
  data-subject export job lifecycle (create, run, status, cancel,
  download, delete) plus anonymization preview/execute with the typed
  confirmation, run status and cancel, and the append-only audit log.

## webhooks (`0.1.0`)

Stable prefix `/api/v1/webhooks` (plus the `/api/v1/m/webhooks` mount).

- What receivers get (issue #568): `payload`, `entity_key` and `document_id` were always
  empty and now have what the event says, personal values included. The test event has
  its message in `payload`. The body is described in the administrator's guide.
- Deliveries without content (issue #568): a delivery whose record was anonymized has
  `emptied_at`, and repeating it is a `409` with `details.reason` = `content_gone`.

- Baseline (#221 split): 6 paths — subscriptions CRUD, deliveries,
  redeliver, secret rotation and test send — with `SubscriptionCreate`
  and error schemas.

## import_export (`0.1.0`)

Stable prefix `/api/v1/import_export` (plus the `/api/v1/m/import_export`
mount).

- Numbers and dates as written (issue #546). **What a file with `1,234.56` does
  has changed:** a run takes `decimal_sign` and `date_order`, and without them
  only `1234.56` and ISO dates are read. Everything else is an error of its row,
  also `1.234`, `1e5`, `20260403` and dates with slashes, which were read by a
  guess (`1234,56` as 123456). A file that writes in two ways is a `400`, and so
  is a setting that the file disproves, and a NUL in a column heading. The additive path
  `POST /import/{entity}/{job_id}/preview` reads an upload again with another
  mapping or setting, and both previews answer `reading`, with the `problem` of a
  setting and a `hint` about cells that a comma may have cut. An export writes
  `1.234` as `1.2340`, so that it cannot be read as a thousand.

- Files that end (issue #512): the job status has `available`, and an expired
  job (`expired`) has no content left. Uploading, running an import and
  exporting are a `409` with `details.reason` = `anonymizing` while personal
  data of the tenant is being anonymized. The preview's fields have the label in
  the caller's language, and the English one in `source_label`.

- Rights and ownership (issue #492): an export needs `export` on the record
  type, an upload `create` (`403`). A job answers `404` to everybody but its
  requester and Tenant Admins, and so does a file whose content its reader
  may no longer see. A `limit` that is no whole number and an empty `columns`
  list are `400`. No path or schema changed.

- Baseline (#221 split): 7 paths — CSV/XLSX import and export job
  lifecycle with download and error reads.

## config_as_code (`0.1.0`)

Stable prefix `/api/v1/config` (plus the `/api/v1/m/config_as_code`
mount).

- Baseline (#221 split): 3 paths — export, plan and apply.

## inventory (`0.1.0`)

Stable prefix `/api/v1/inventory` (plus the `/api/v1/m/inventory` mount).

- Baseline (#221 split): 1 path — stock lookup.

## notifications (`0.1.0`)

Stable prefix `/api/v1/notifications` (plus the `/api/v1/m/notifications`
mount).

- `GET /unread-count` has the additive `newest_id`, the newest row whether it is
  read or not, so that a client sees that one arrived while the count stayed the
  same (issue #546).
- Baseline (#221 split): 6 paths — inbox, notification reads and
  state changes.

## sales (`0.1.0`)

- Routes that can be repeated (issue #421): `make-order` and `make-delivery` take an additive
  `Idempotency-Key` header. The same key and body get the first answer again,
  with `Idempotent-Replay: true`, and nothing is done twice; the same key with
  another body is a `422`.

## crm (`0.3.0`)

No stable prefix: serves under `/api/v1/m/crm`.

- Routes that can be repeated (issue #421): `/leads/{id}/convert` takes an additive
  `Idempotency-Key` header. The same key and body get the first answer again,
  with `Idempotent-Replay: true`, and nothing is done twice; the same key with
  another body is a `422`.

- Baseline (#221 split): lead conversion and summary paths.

## accounting (`0.1.0`)

Stable prefix `/api/v1/accounting` (plus the `/api/v1/m/accounting` mount).

- Statement column labels (issue #64): `StatementPeriodResponse` gains
  additive `label_code` (`as_of`/`date`/`range`) and `label_args` (ISO
  dates), so the web renders a localized header instead of printing the
  backend's English data label. Existing `label`/dates are unchanged.

- Baseline (issue #59): 8 paths — trial balance, account and subtree
  balances, monthly period generation, period close/reopen, year close
  with a closing journal, year reopen, and year closing state.

## printing (`0.2.0`)

No stable prefix: serves under `/api/v1/m/printing`.

- Print on every document (issue #490):
  - `GET /formats/choices`: the formats a person can print a record type or a
    document with, the default first; empty without the print right.
  - Printing and following a print need the `print` right on the document, no
    longer `read` on the print formats or print jobs.
  - `POST /batches/render` takes an optional `format_id`; without it the
    default format is used as before.

- Prints that are stopped (issue #477):
  - `error` of a job or batch can also be `out_of_memory` or `crashed`.
  - A preview, browser HTML or saving a format that passes a limit is a 400 with
    the code `printing.jobs.error.too_heavy`, `.out_of_memory` or `.crashed`; a
    409 with `details.reason` = `busy` when the tenant already has one running, or
    too many run at once.
  - The 503 without a PDF backend or storage has a text for people; the cause is
    in `details.reason`.

- How prints end and what versions hold (issues #461, #454):
  - `error` of a job or batch is a reason (`template_error`, `too_heavy`,
    `unavailable`, `no_file`, `expired`), no longer the text of an exception.
  - Making a format the default is a 409 when somebody else just did the same
    for another format of the entity.
  - Asking for a print is a 409 with `details.reason` = `anonymizing` while
    personal data of the tenant is being anonymized.
  - A job belongs to the person who asked for it. A finished job or batch is a
    404 for a person who may no longer read or print what it shows. Download
    links last five minutes.
  - `GET /formats/{id}/versions` returns everything a version holds: also the
    first-page header and footer, margins, custom size, page numbers and
    watermark. Breaking by the classifier (newly required properties).
  - `POST /formats/{id}/restore` brings the title back too, and is a 409 when
    another format has it.

- Baseline (#221 split): print-format CRUD, field listing and preview.

## labels (`0.1.0`)

Mount `/api/v1/m/labels`.

- Baseline (issue #90): label templates (list, read, create, change, reset
  or delete, fields, preview), the rows of a print with its preview, and
  print jobs with the log and the link to the file. Label stock uses the
  generic resource API (`labels.LabelStock`).
