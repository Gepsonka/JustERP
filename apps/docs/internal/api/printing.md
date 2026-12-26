---
title: "Printing in the worker"
---

# Printing: Jinja HTML to PDF (`ARCHITECTURE.md` §17.6, §20)

The `printing` module owns document templates end to end: the
`printing.print_format` / `printing.print_job` entities and their
metadata, the slice-1 `printing.print_format_version` /
`printing.print_log` / `printing.print_batch` tables, the sandboxed
Jinja renderer, the `printing.render_pdf` and `printing.render_batch`
worker handlers, the `/api/v1/m/printing` routes, and the editor
frontend. `erp_printing.prints` holds how a print waits and ends,
`erp_printing.access` who may fetch the file, `erp_printing.formats` what holds
for every saved format. The kernel never imports it; both sides meet through the
`printing.render` feature and the transactional outbox. Batch
completion notifies best-effort through `notifications.send` with
`fallback="skip"` (declared in `uses`), so the job never depends on
that module.

## Data model

The two entities are generated from `metadata/entities`; the version history,
the print log and the batches are no entities and are declared in
`metadata/tables`. Who printed what (`format_id`, the field names, the file) are
`internal_columns` of `PrintJob`: only the printing API reads them.

- `printing.print_format`: `entity_key`, `title`, `template`,
  `header_html`, `footer_html`, paper geometry
  (`paper_size`, `orientation`, four margins in mm), `is_default`,
  `disabled`, `is_system`, `template_version`, and `shipped_key` for a
  module's format. Unique per `(tenant, entity, title)` among live rows; the
  `name` is random, so a title is free again after deleting. Sizes and geometry
  are check-constrained, and the template columns carry byte caps.
- `printing.print_job`: `format_id`, `entity_key`, `document_id`,
  pinned `document_version` / `format_version`, `shown_fields` (the names of
  the fields the print shows, never a value), `status`
  (`queued → rendering → done|failed`), `requested_by`, `pdf_key`,
  `pdf_size`, `error` (a reason, see below), `finished_at`. A partial unique
  index over document, format, both versions, requester and `shown_fields` in
  live statuses makes renders idempotent: a repeated request reuses the
  person's running or finished job, and a failed row falls outside the index so
  the next attempt starts fresh.
- `printing.print_input`: what a waiting job or batch shows, as its requester
  may read it (256 KiB cap for one document). Deleted in the transaction that
  ends the print. It is a table of its own because `print_job` and
  `print_batch` are audited, and audit rows stay for ever. **Never audit this
  table, and never copy values into a job, a batch, the log, an event, an error
  or a log line.** `audit_table(..., redact=)` is no way out for an entity's
  table: the metadata sync registers it again without the redaction.
- `printing.print_format_version`: an immutable copy of everything that decides
  what a print looks like (`formats.VERSIONED`), one row per
  `template_version`. Restores copy an old row forward as a new version. Unique
  per
  `(tenant, format, version)` and named `PRINTFVER-<format id>-v<n>`; a
  save that would take an existing version number fails with `409` and
  changes nothing. Removed with the format row (`ON DELETE CASCADE`).
- `printing.print_log`: who rendered what (`entity_key`, nullable
  `document_id` for lists, nullable `format_id`, `format_version`,
  `output_kind` in `pdf|html|email`, `requested_by`). Written when a
  job is queued, listed at `GET .../logs` (format `write` grant).
- `printing.print_batch`: list/batch renders (`entity_key`, nullable
  `format_id`, `format_version`, `mode` in `combined|zip|list`,
  `status`, `total`/`done_count` progress, `document_ids[]`,
  `shown_fields`, `list_columns[]`,
  `result_key`/`result_size`/`result_mime`, `error`, `requested_by`).
  A list keeps the ids of its rows, not its filters, which can hold values too.
  Documents are permission-filtered at request time; the worker renders
  in `BATCH_CHUNK_SIZE` (50) chunks with bounded memory.

### Saving a format

Formats are written by the printing API, by the generic record API (the "New"
form and the MCP tools) and by other modules' seeds. The rules are therefore
write hooks on the table (`formats.register_write_hooks`), not code of a route:

- before a write, a change to a `VERSIONED` column adds one to
  `template_version`; changing `entity_key` or deleting a shipped format is
  refused;
- after it, every new `template_version` gets its row in
  `print_format_version`, in the same transaction, and a format saved as the
  default clears the entity's old default.

They run for tenants without Printing too, because Purchasing seeds its formats
there. A document hook (`check_format_document`) compiles the templates and
checks the paper for the generic API; the printing API calls the same
`check_format`. When you add a column that changes the print, add it to
`VERSIONED` and to `metadata/tables/print_format_version.yaml`.

### Shipped formats

Module formats ship as data, not migrations: `on_install` /
`on_upgrade` call `ensure_default_formats`, which inserts what is missing for
the entities the tenant actually has (checked against `meta.entity` — the
kernel catalog any module may read) and never touches tenant rows. A shipped
format is found by its `key` (`shipped_key`), so the tenant may rename it.
**Never change a key**: every tenant would get the format again. A taken title
gets a number, and a new format becomes the default only where the entity has
none.
Enabling CRM later does not retro-seed; the docs point at the template
to paste. Other modules (Sales, Purchasing) seed their own shipped
defaults through the `printing.formats` service
(`PrintFormatsService.ensure_defaults(connection, tenant_id=..., formats=...)`)
from their own `on_install`/`on_upgrade`; it runs the same insert, version
row included, so no other module writes the printing tables.

## Page setup (`erp_printing.pdf`, `erp_printing.service`)

`PageOptions` covers `A3/A4/A5/Letter/Legal/Custom` (custom dimensions
50–2000 mm) with orientation, margins, and page numbers
(`@page @bottom-right "Page X of Y"` via counters, toggle per format).
`wrap_document_html` adds repeating headers (`thead`), kept-together
rows (`break-inside: avoid`), first-page letterhead variants
(`@page :first` with `header-first`/`footer-first` running elements),
and `DRAFT`/`CANCELLED` watermarks from `docstatus`
(`watermark_for_snapshot`, toggle per format). `wrap_list_html` is the
built-in list format: escaped values in a repeating-header table.
Barcode/QR arrive as allowlisted `barcode`/`qrcode` Jinja filters:
`barcode` encodes real Code 128 via `python-barcode` (printable ASCII
only, 10-module quiet zone) and `qrcode` real QR Model 2 matrices via
`segno` (`micro=False`, selectable `L`/`M`/`Q`/`H` error correction,
4-module quiet zone), each drawn as static `svg/g/rect` shapes the
sanitizer keeps (200 UTF-8 byte cap, markup escaped into `<title>`
only). Both PDF backends resolve only `data:` image URIs.

## Request flow

1. `POST .../formats/{id}/render` (needs `read` on the format and
   `read` on the document entity) loads the format and the document
   through the single read path (`read_document`: record rules, field
   permissions, 404 for hidden or foreign rows), pins the snapshot,
   and reuses or inserts the job row. A live job that waited longer than
   `prints.WAIT_MINUTES` (30) is ended first instead of being reused.
2. The same transaction emits `printing.render_requested` to
   `events.outbox`. The outbox is the handoff by design: the event
   commits with the job row, and only the worker consumes the job queue
   (`erp_core.data.components`).
3. The dispatcher moves the event to the `default` queue; the runner
   dedupes by `event_id` and invokes `render_pdf(event, ctx)` with a
   300 s timeout inside the job's tenant transaction.
4. The handler claims the row (`queued → rendering`; a redelivery finds
   no `queued` row and renders nothing twice), renders HTML through
   the sandbox with the recorded version of the format, converts it with the
   PDF backend, PUTs the bytes to `t/{tenant}/printing/{job}/document.pdf`, and
   ends the job (`end_print`), which also deletes its input.

### Every print ends

| `error`          | When                                                                                                                                 | Tried again               |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------------ | ------------------------- |
| `template_error` | the template or the PDF backend cannot render this document                                                                          | no                        |
| `too_heavy`      | an attempt passed `_PRINT_SECONDS` / `_BATCH_SECONDS`, which are below the runner's timeout                                          | no                        |
| `unavailable`    | no PDF backend, or no storage configured                                                                                             | no                        |
| `no_file`        | anything else, such as storage that refuses or stays silent for `_STORE_SECONDS`                                                     | yes; the last one ends it |
| `expired`        | it waited longer than `WAIT_MINUTES` (no worker, a lost event, or a worker killed mid-attempt), or `printing.end_waiting` stopped it | —                         |

The runner runs an attempt in one transaction and rolls it back when it raises,
is cut off or dies: the job is `queued` again, and the failure cannot be written
down. So the handler raises only while another attempt follows. Its work runs in
a savepoint, so a database error does not stop the failure from being stored.
What is left `queued` for good is ended by `printing.end_overdue_prints`, every
ten minutes per tenant; it skips rows a worker has locked. It also deletes input
whose print is gone.

**Anonymization stops prints.** Compliance calls the `printing.end_waiting`
feature at the end of a run. It ends all waiting prints of the tenant and
deletes their input. A print the worker is making is locked, and the run does
not wait for it: right before storing the file the worker deletes the input
itself (`take_input`), and when it is gone the print ends as `expired` without a
file. So keep `take_input` in front of every upload. What stays possible: a
print requested in a transaction that overlaps the last moment of the run.

The error column holds the reason only. The log names just the exception type of
template and PDF errors, because their messages can quote the document.

### Fetching the file

`GET .../jobs/{id}` serves the status; when done it includes a
presigned GET URL (five minutes). Non-admins see only their own
(`requested_by`) jobs. A finished job or batch is a 404 unless the caller may
still read and print every document in it and read every field in
`shown_fields` (`access.may_still_see`).

Slice 1 adds: `GET .../formats/{id}/versions` and
`POST .../formats/{id}/restore` (restore-as-new);
`POST .../formats/{id}/html` (browser HTML, logged as `html`);
`POST .../lists/render` (built-in table; `MAX_LIST_ROWS` 500 with a
"narrow the filters" 400); `POST .../batches/render` (`combined`/`zip`;
`MAX_BATCH_DOCUMENTS` 500 with a "split the selection" 400; snapshots
pinned per document); `GET .../batches/{id}` (progress + presigned
PDF/ZIP URL). Single renders need `read` + `print` on the document;
lists/batches need both on the entity. `GET .../logs` needs the format
`write` grant (Tenant Admin).

## Sandbox rules (`erp_printing.sandbox`, `_render_child.py`)

Templates are hostile. Every compile and render runs in a killable
child process (`sys.executable -I _render_child.py`, JSON over stdio):
the child imports nothing but the standard library, jinja2, and the
sibling `sandbox.py` loaded by path — the `erp_printing` package
(`__init__`, the API, the engine, settings) never loads in it, and
there is no DB, network, engine, or settings access. A `sandbox.py`
with relative or `erp_*` imports would silently re-enter the package;
`test_sandbox.py` pins the absence with an AST check. Limits in the
child: 512 MiB address space, CPU budget of wall timeout + 10 s, small
file-write cap; the parent additionally kills the whole process group past
`RENDER_TIMEOUT_SECONDS` (10 s) and maps kills, OOM, and crashes to
`TemplateRenderError`. Save-time checks compile in the same child.

Inside the child, defence in depth (`_HardenedEnvironment`): constant
folding disabled (`optimized=False`, so `9**(9**9)` cannot evaluate at
compile time), `**`/`*`/`%` intercepted before allocating (exponent,
base, repetition, and printf width/precision caps), `str.format` and
`str.format_map` refused, width-capped string padding methods
(`center`/`ljust`/`rjust`/`zfill`/`expandtabs`) and width-capped
`format`/`indent` filters — plus the pre-existing allowlists,
`StrictUndefined`, autoescape, capped `range`, and the output cap.
Every failure surfaces as `PrintTemplateError`. `test_sandbox.py` pins
the payload battery (`__class__` walks, `cycler` globals, includes,
allocation bombs, killed triple-nested loops with pid-gone and
over/under-cap outputs); extend it with any new vector before
widening anything.

## Preview (`erp_printing.sanitize`)

The preview endpoint returns HTML, never bytes. It is scrubbed with a
stdlib allowlist sanitizer (no `bleach` dependency) and served with a
restrictive `Content-Security-Policy` meta tag; the editor additionally
confines it to `<iframe sandbox="">`.

The PDF path sanitizes separately (`sanitize_pdf_html`, applied by
both backends before typesetting): `meta`/`link`/`base` go entirely,
`@font-face` and non-`data:` `url()` are stripped from style blocks,
and `img src` keeps only `data:` URIs. WeasyPrint additionally
resolves URLs through a deny-all fetcher (`print_url_fetcher`:
`data:` images up to 2 MiB only, everything else raises; `base_url`
is always `None` and `attachments` are never passed), so even
sanitizer misses degrade to skipped resources with zero requests
leaving the worker — pinned by the counting-server integration test.
There is deliberately no attachment-inlining helper: it would need
storage access inside a sandbox that must stay offline, so logos are
pasted `data:` URIs instead.

## PDF backends (`erp_printing.pdf`)

Rendering goes through the `PdfRenderer` protocol. WeasyPrint
(BSD-3-Clause) is the production backend, imported lazily so a machine
without Pango fails with an actionable `PdfUnavailableError` instead of
at import time. `TestDoublePdfRenderer` emits deterministic, parseable
PDF bytes with correct xref offsets and no timestamps — the default in
tests and Pango-less environments via
`PRINTING_PDF_BACKEND=test-double`. Never add a GPL/AGPL renderer and
never shell out to a browser. Page geometry travels as `@page` CSS in
the wrapped HTML, so backends need no extra configuration.

## Feature and permissions

`provides.features: [printing.render, printing.formats, printing.end_waiting]`
(`printing.formats` is the format seeding service above, `printing.end_waiting`
is what anonymization calls), with
`printing.render` carrying an availability probe on
S3 configuration (no file store, no finished PDFs). The API returns
503 with the feature id when it is unavailable. Permissions ship in
`metadata/permissions.yaml`: Tenant Admin manages formats and sees all
jobs; `Sales User`/`Sales Manager`/`All` read formats and jobs, and
rendering additionally requires the document's own `read` grant per
request — format grants never widen document access.

## Frontend and shell mounting

The editor (`@justerp/module-printing`) contributes
`/printing/formats` and `/printing/formats/:formatId` plus a Print
Formats navigation entry. The shell mounts module routes generically
(`useModuleRoutes` in `apps/web/src/App.tsx`, subscribed to the
frontend registry): before navigation verdicts land every registered
module reads as enabled; a disabled module's pages unmount to the
`*` route. Module pages must keep working under that rule — never
assume enablement in the component, let the API 404.
