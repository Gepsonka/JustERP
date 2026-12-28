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
`erp_printing.rendering` makes PDFs and clean previews in child processes,
`erp_printing.access` who may fetch the file, `erp_printing.formats` what holds
for every saved format. The kernel never imports it; both sides meet through the
`printing.render` feature and the transactional outbox. Batch
completion notifies best-effort through `notifications.send` with
`fallback="skip"` (declared in `uses`), so the job never depends on
that module.

## Data model

The two entities are generated from their definitions; the version history,
the print log and the batches are no entities and are declared as
tables. Who printed what (`format_id`, the field names, the file) are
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
  the fields the print shows and the ids of the linked records it names, never a
  value), `status`
  (`queued → rendering → done|failed`), `requested_by`, `pdf_key`,
  `pdf_size`, `error` (a reason, see below), `finished_at`. A partial unique
  index over document, format, both versions, requester and `shown_fields` in
  live statuses makes renders idempotent: a repeated request reuses the
  person's running or finished job, and a failed row falls outside the index so
  the next attempt starts fresh.
- `printing.print_input`: what a waiting job or batch shows, as its requester may read
  it (2 MB for one document, 100 MB for a request: `service.check_size`, asked after
  each document that is read). Deleted in the transaction that ends the print. It is a
  table of its own because `print_job` and `print_batch` are audited, and audit rows
  stay for ever. **Never audit this table, and never copy values into a job, a batch,
  the log, an event, an error or a log line.** `audit_table(..., redact=)` is no way
  out for an entity's table: the metadata sync registers it again without the
  redaction.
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
  in `BATCH_CHUNK_SIZE` (50) chunks with bounded memory. A document in a ZIP is
  made by the same function as a single print (`service.render_format_page`), so
  it has the same language, header and footer. So is one in a combined PDF: the
  child lays out each document on its own and joins the pages
  (`PdfRenderer.render_joined`), so page numbers and watermarks are its own. They
  share the fonts, which would take most of the memory otherwise.

### Saving a format

Formats are written by the printing API, by the generic record API (the "New"
form and the MCP tools) and by other modules' seeds. The rules are therefore
write hooks on the table (`formats.register_write_hooks`), not code of a route:

- before a write, a change to a `VERSIONED` column adds one to
  `template_version`; changing `entity_key` or deleting a shipped format is
  refused;
- a format saved as the default clears the entity's old default. The unique
  index `uq_print_format_one_default` has the last word: of two people who do
  this at once, the second gets a 409. The record API takes the text for it from
  the catalog too: `<module>.conflict.<index>` words the conflict of a unique
  index;
- after the write, every new `template_version` gets its row in
  `print_format_version`, in the same transaction.

They run for tenants without Printing too, because Purchasing seeds its formats
there. A document hook (`check_format_document`) compiles the templates and
checks the paper for the generic API; the printing API calls the same
`check_format`. Compiling finds syntax errors only: what the sandbox refuses
while a template runs, such as an `include`, fails when it renders. When you add a column that changes the print, add it to
`VERSIONED` and to the table `printing.print_format_version`.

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
to paste. Other modules (Sales, Purchasing, Invoicing, Payments) seed their own shipped
defaults through the `printing.formats` service
(`PrintFormatsService.ensure_defaults(connection, tenant_id=..., formats=...)`)
from their own `on_install`/`on_upgrade`; it runs the same insert, version
row included, so no other module writes the printing tables. They also provide
the list as `print_formats.<module>`: when Printing is installed or upgraded, it
seeds the lists of the tenant's enabled modules, so the order of enabling does not
matter.

These modules ship a `layout`, not a template. `erp_printing.layout` turns it into the
stored template, and `DOCUMENT_CSS` there is the look of all of them; change the look
there, never in a module. The generated Jinja calculates nothing: every amount is a
stored field. The snapshot leaves hidden fields out, and every value is printed only
when it is there, so a format needs no rights of its own. The tax rate of a line is its
`applied_tax_rate`; an invoice from before that was stored gets it from the document's
tax rows, and where more than one row could be meant, the category is printed instead of
a guess. A line with `reverse_charge` prints that name, not the rate: nothing is
charged. The stylesheet must not use `>`, the sanitizer escapes it. The letterhead
has the name of the tenant. A document that stores our company, such as an invoice, says
so with `company` in its layout: then the stored name and address stand there, and the
name of the tenant only on a draft. Never print today's company on a document that was
issued before.

### Linked records

The snapshot holds the ids of linked records. `erp_printing.links` looks their titles up
with `link_labels` of the SDK, for the fields of the document and of its table rows, as
far as the person who prints may read the records. The titles are kept in `print_input`
beside the documents (`{"rows", "titles"}`) and reach a template as `titles`.
`shown_fields` gets an entry `entity@field@check@ids` for every entity with a title: the
field the titles come from and the ids of the records. `may_still_see` refuses the file
when the reader may no longer read one of them or that field, whatever the document
links to by then. A deleted record counts as one nobody may read. The check is of the
titles, so a renamed customer does not reuse the finished PDF; it is four digits long so
that it cannot confirm a guessed name after an anonymization.

### Empty values

`None` prints nothing, wherever the sandbox would turn it into text: in
`{{ … }}`, `~`, `%`, `join` and the text filters. An undefined name still fails.

The words are `printing.document.*` and `<module>.print.*` of the catalogs. A
tenant's stored template is not changed by an update, but the texts and the
stylesheet are not stored with it: **never remove a text or a `print-` class** a
shipped layout has used.

## Page setup (`erp_printing.pdf`, `erp_printing.service`)

`PageOptions` covers `A3/A4/A5/Letter/Legal/Custom` (custom dimensions
50–2000 mm) with orientation, margins, and page numbers
(`@page @bottom-right "Page X of Y"` via counters, toggle per format;
`page_number_text` has the words in the language of the document).
`wrap_document_html` adds repeating headers (`thead`), kept-together
rows (`break-inside: avoid`), first-page letterhead variants
(`@page :first` with `header-first`/`footer-first` running elements),
and `DRAFT`/`CANCELLED` watermarks from `docstatus`
(`watermark_for_snapshot`, toggle per format; `DRAFT` only where
`meta.entity.is_submittable`). The footer stands before the body in the HTML:
a running element is on the pages from its place on, so at the end it would be on
the last page only. `wrap_list_html` is the
built-in list format: escaped values in a repeating-header table.
Barcode/QR arrive as allowlisted `barcode`/`qrcode` Jinja filters:
`barcode` encodes real Code 128 via `python-barcode` (printable ASCII
only, 10-module quiet zone) and `qrcode` real QR Model 2 matrices via
`segno` (`micro=False`, selectable `L`/`M`/`Q`/`H` error correction,
4-module quiet zone), each drawn as static `svg/g/rect` shapes the
sanitizer keeps (200 UTF-8 byte cap, markup escaped into `<title>`
only). Both PDF backends resolve only `data:` image URIs.

## Request flow

1. `POST .../formats/{id}/render` (needs `read` and `print` on the
   document, nothing on the format) loads the format and the document
   through the single read path (`read_document`: record rules, field
   permissions, 404 for hidden or foreign rows), puts what it shows in
   `print_input`, and reuses or inserts the job row. A live job that waited longer than
   `prints.WAIT_MINUTES` (30; `BATCH_WAIT_MINUTES`, 180, for a batch) is ended first instead of being reused.
2. The same transaction puts a message for the job `printing.render_pdf` on the
   `long` queue (`prints.queue_print`), so there is one exactly when the job row is
   there. A batch or list does the same for `printing.render_batch`.
3. A worker takes it when it is the tenant's turn (see
   [Who waits for whom](#who-waits-for-whom)) and calls `render_pdf(ctx, job_id)`
   with a 300 s timeout inside the job's tenant transaction.
4. The handler claims the row (`queued → rendering`; a redelivery finds
   no `queued` row and renders nothing twice), renders HTML through
   the sandbox with the recorded version of the format, has a child process make
   the PDF, PUTs the bytes to `t/{tenant}/printing/{job}/document.pdf` with the
   name of the download (`erp_printing.filenames`) as its `Content-Disposition`,
   so the name is in no table and goes with the file, and
   ends the job (`end_print`), which also deletes its input.

### Who waits for whom

Printing decides none of this: it says that a batch is `bulk` work and a single
print is not. The rules belong to the `long` queue
([Architecture §13.3](/root/ARCHITECTURE#133-background-jobs)):

| Rule                                                                                                 | Holds for              |
| ---------------------------------------------------------------------------------------------------- | ---------------------- |
| A tenant has one single print and one batch or list running, never more                              | the whole installation |
| A tenant with nothing of that kind running comes first, then the one whose last start is longest ago | the whole installation |
| Two jobs run at once (`CHILD_PROCESSES`); batches leave one place free, and so do single prints      | each worker            |

- A kind is what shares places: batches and lists with the other bulk work, single
  prints with the other quick jobs. So a running batch holds back the tenant's
  next bulk job while others wait for one, but none of its single prints.
- With `CHILD_PROCESSES=1` a worker has one place for everything, so a print waits
  for a batch. Run a second worker then.
- After a worker died, its prints count as running until their lease ends (a
  minute); then another worker makes them.

**A batch that would take too long is refused** when it is asked for, with 400 and
`printing.error.request_too_large`. `batches.most_rows_in_time` allows for 0.4 s
for each document and 0.01 s for each table row, together 500 of the 800 seconds
an attempt has: about 48,000 rows in 45 documents. Invoices of 1,000 lines took that long on a
slow server, and a third of it on a fast one. A template that needs far more for a row can still
reach the limit; the batch ends as `too_heavy` then.

### Every print ends

| `error`          | When                                                                                                                                           | Tried again               |
| ---------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------- |
| `template_error` | the template or the PDF backend cannot render this document                                                                                    | no                        |
| `too_heavy`      | an attempt passed `_PRINT_SECONDS` / `_BATCH_SECONDS`, which are below the runner's timeout, or a template its own limit                       | no                        |
| `out_of_memory`  | a child process passed its memory limit, or made more than it may return                                                                       | no                        |
| `crashed`        | a child process ended without an answer                                                                                                        | no                        |
| `unavailable`    | no PDF backend, or no storage configured                                                                                                       | no                        |
| `no_file`        | anything else, such as storage that refuses or stays silent for `_STORE_SECONDS`, or no free place for a child process                         | yes; the last one ends it |
| `expired`        | it waited longer than `WAIT_MINUTES` or `BATCH_WAIT_MINUTES` (no worker, or a worker killed mid-attempt), or `printing.end_waiting` stopped it | —                         |

A preview and saving a format answer with the same texts
(`rendering.stopped_problem`). Without a PDF backend or storage, asking for a
print is a 503 with the text of `unavailable`; `details.reason` holds the cause
for the administrator.

The runner runs an attempt in one transaction and rolls it back when it raises,
is cut off or dies: the job is `queued` again, and the failure cannot be written
down. So the handler raises only while another attempt follows. Its work runs in
a savepoint, so a database error does not stop the failure from being stored.
What is left `queued` for good is ended by `printing.end_overdue_prints`, every
ten minutes per tenant; it skips rows a worker has locked.
`printing.delete_leftovers` deletes input whose print is gone and the files of
failed prints. It also runs while the tenant is suspended.

**Anonymization stops prints.** Compliance calls the `printing.end_waiting`
feature at the end of a run. It ends all waiting prints of the tenant and
deletes their input. For a print the worker is making, two things can happen.
Right before storing the file the worker deletes the input itself
(`take_input`): when it is gone, the print ends as `expired` without a file.
When the worker is already storing the file, the run waits for that, at most
`_STORE_SECONDS`. So keep `take_input` in front of every upload.

A print can also be requested while the run commits. Both lock Printing's own
row of the tenant in `meta.tenant_module` (`hold_off_anonymization`,
`end_waiting`): the print is either ended by the run, or it waits and reads the
new values. Call `hold_off_anonymization` before reading what a new kind of
print shows.

- The row is there for every tenant that can print. The tenant's own row would
  be too, but tree and fiscal year changes lock that one, and they would wait
  for a run as well.
- A run lasts as long as its slowest storage call, and whoever waits holds a
  database connection. So a print request gives up after two seconds
  (`_LOCK_WAIT`) with a 409, `details.reason` = `anonymizing`, which the print
  button words in the person's language.
- A worker that claims a held print does not wait at all (`NOWAIT`), so held
  prints take no place from other tenants. It raises `TryLaterError`, which is no
  failed attempt: the print looks again after a quarter of the time it has waited,
  between 2 and 60 seconds, until the run has ended it or it has waited too long.
- Before it stores the file (`take_input`) the worker waits up to two seconds. A
  print cut off there is made again about 15 seconds later.
- A print that failed ends at once, also during a run. When `end_print` cannot
  delete the input within two seconds, it leaves that to the run, or to the
  clean-up if the run fails.

A run skips a tenant that has Printing switched off. So the worker asks, without
the cache, whether the module is still on before it stores a file, and ends the
print as `expired` if it is not.

**A failed print leaves no file.** An upload can finish after its attempt was
given up, or right before the worker dies. The keys follow from the id
(`erp_printing.files`), so the same clean-up deletes the possible files of failed
prints, however old they are. `files_gone_at` marks the ones it is done with:
the deletion succeeded, and the print failed more than an hour ago, so no upload
can still be under way.

The error column holds the reason only; `prints.FailureReason` is the list, and
a test compares the metadata and the texts with it. The log names just the
exception type of template and PDF errors, because their messages can quote the
document. WeasyPrint's own log is switched off for the same reason.

### Fetching the file

`GET .../jobs/{id}` serves the status; when done it includes a
presigned GET URL (five minutes). Non-admins see only their own
(`requested_by`) jobs. A finished job or batch is a 404 unless the caller may
still read and print every document in it, read every field in `shown_fields`,
and read the linked records it names (`access.may_still_see`).

The button asks for the status every few seconds, so that check reads no
document: it counts the ids the caller still finds in a list, and takes the
fields from their rights. Only when a field is left over does it read the
documents, because a share opens more fields of its own document.

A batch reads its documents, their rows and the titles of their links together
(`documents.read_in_pages`, on `read_documents` of the SDK), with the rights each
would be read with alone. A page has up to 200 documents and about 20,000 table
rows; a document with more rows is a page of its own. The rows are counted
before they are read: more than can be printed in time
([Who waits for whom](#who-waits-for-whom)) are refused by the count. Reading alone,
as before a finished batch is handed out, may take 250,000. From the second page on, the documents are
read again right before their rows, so both show the same state. Sizes are checked after each page, so a selection that is
too large never is in memory as a whole.
So 200 invoices take as many queries as 20, just under 60, and the status of the
finished batch about 25. `test_invoicing_print_people.py` holds both numbers.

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

## Child processes

Templates are hostile, and a layout can keep WeasyPrint busy for hours. A thread
cannot be stopped, so nothing of a print runs in the worker or the API itself.
Three small scripts do it, each in a process of its own that is killed when it
passes a limit:

| Script              | What it does                                    | Seconds                                             | Memory  |
| ------------------- | ----------------------------------------------- | --------------------------------------------------- | ------- |
| `_render_child.py`  | checks or renders all templates of one format   | `RENDER_TIMEOUT_SECONDS` (10)                       | 512 MiB |
| `_pdf_child.py`     | typesets a PDF, a combined one, or 50 for a ZIP | what is left of `_PRINT_SECONDS` / `_BATCH_SECONDS` | 2 GiB   |
| `_preview_child.py` | cleans the HTML of a preview                    | `RENDER_TIMEOUT_SECONDS` (10)                       | 512 MiB |

They share the kernel's runner, `erp_core.child_process.run_child`. Any module
can use it for work that may get out of hand; `erp_core.child_side.serve` is its
other half, inside the child. What the runner promises:

- **It ends.** The process group is killed at the time limit, when the caller is
  cancelled, and also after a normal answer. When the parent is killed, the child
  notices and kills itself. A process that leaves the group is not killed, but
  the call does not wait for it.
- **It knows nothing.** The environment holds the search path, the language and
  the settings of fonts, no database address, key or token. After loading its
  code, a child opens only its own code, and only to read. It has no network, no
  other programs and no signals to other processes. An audit hook of Python
  refuses all that. The hook catches a gap in the rules of Jinja or WeasyPrint.
  It is **no wall against code that runs in the child**: Python code can get
  around it, and so can a flaw in a C library, such as the one that reads fonts.
- **Its memory is limited** with `RLIMIT_AS`. macOS ignores that limit, so there
  a thread in the child watches its size.
- **Two run at once** in one worker or API process, and one for each tenant and
  kind of work (`ChildCaller.kind`). So a tenant with heavy previews waits for
  itself and not everybody for it. Only two tenants with heavy work at the same
  moment keep a fourth waiting.
- **Nobody waits long.** Who gets no place in time gets `ChildBusyError`. A person
  waits 3 seconds, then the answer is a 409 with `details.reason` = `busy`. The
  worker starts no more jobs than it has places. Should one be missing anyway for
  5 seconds, the print comes back later, which is no failed attempt.
- **Errors do not quote.** A child names the type of an exception, never its
  text, because that can repeat the document. Before a log it is cut to 100 plain
  characters.

`CHILD_PROCESSES` and `PRINTING_PDF_MEMORY_MB` change the number of places and
the memory of `_pdf_child.py`. The worker makes up to two PDFs at a time, so it
needs room for two; the API makes none, and needs 512 MiB for each place.

A child per print costs about half a second, nearly all of it for loading
WeasyPrint; the layout of a normal page takes less than 0.1 s. That is why one
child makes all PDFs of a ZIP chunk or a whole combined PDF and renders all templates of a format, and
why there is no pool of waiting children: it would hold 200 MiB each, and need
rules for when to replace them.

When you write a child script, load everything it needs before `serve` closes
the door, and use `bare_package` to import from the module without its
`__init__`, which would load the engine. `test_sandbox.py` checks that the
template child loads neither the engine nor settings. Tests of a worker's ending
use `misbehave` from `printing_helpers.py`: a typesetter that loops, hoards
memory, crashes or refuses.

## Sandbox rules (`erp_printing.sandbox`)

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

The preview endpoint and the page for browser printing return a `LateResponse`
(`erp_printing.late`): the endpoint reads what the page shows, the transaction
ends, and only then the page is rendered. So a slow preview holds no database
connection, and it is stopped when the browser hangs up. The editor hangs up when
it asks for a newer preview. Saving a format still checks its templates inside
the transaction, because the record API saves formats too.

The preview endpoint returns HTML, never bytes. It is scrubbed in a child
process, because some style sheets take minutes, with a
stdlib allowlist sanitizer (no `bleach` dependency) and served with a
restrictive `Content-Security-Policy` meta tag; the editor additionally
confines it to `<iframe sandbox="">`.

The PDF path sanitizes separately (`sanitize_pdf_html`, applied by
both backends before typesetting): `meta`/`link`/`base` go entirely,
`@font-face` and non-`data:` `url()` are stripped from style blocks,
and `img src` keeps only `data:` URIs. WeasyPrint additionally
resolves URLs through a deny-all fetcher (`data_image`: `data:` images
up to 2 MiB only, everything else raises; `base_url` is always `None`
and `attachments` are never passed), also those inside an embedded SVG,
so even sanitizer misses degrade to skipped resources with zero requests
leaving the worker — pinned by counting-server tests. The fetcher must be
a subclass of WeasyPrint's `URLFetcher`: with a plain function every
print with an image failed. The tests in `test_pdf.py` that use the real
WeasyPrint skip where Pango is missing, but never in CI.
There is deliberately no attachment-inlining helper: it would need
storage access inside a sandbox that must stay offline, so logos are
pasted `data:` URIs instead.

## PDF backends (`erp_printing.pdf`)

Rendering goes through the `PdfRenderer` protocol. WeasyPrint
(BSD-3-Clause) is the production backend. Only the child process typesets with
it; the API loads it once to say whether it is there. It is imported lazily so a machine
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
jobs; `Sales User`/`Sales Manager`/`All` read formats and jobs. Those grants
are for the settings pages.

Printing itself asks for the document's `read` and `print` alone. A role with
`print` on its documents and nothing on the formats, such as Purchase Manager,
can print. It gets the names of the formats and the finished file, never what a
template says: the text of a template error is for people who read formats. The module profile still counts: the `Printer` dependency of
`api.py` refuses people for whom printing is blocked. Asking for a preview with
sample data, not a document, takes `read` on the formats.

`GET .../formats/choices?entity=&document_id=` answers what a person can print
with: `id`, `title` and `is_default` of the enabled formats, the default first.
It is an empty list without the `print` right, not a 403, because every form
asks it.

Every shipped role that works with a document (creates, edits, submits or
cancels it) has `print` on it. `test_printing_shipped_roles.py` reads the
permissions of all modules and names who lacks it. A role that only reads a
document, and a record type nobody prints, need an entry with a reason there.

## Frontend and shell mounting

The editor (`@justerp/module-printing`) contributes
`/printing/formats` and `/printing/formats/:formatId` plus a Print
Formats navigation entry. The shell mounts module routes generically
(`useModuleRoutes` in `apps/web/src/App.tsx`, subscribed to the
frontend registry): before navigation verdicts land every registered
module reads as enabled; a disabled module's pages unmount to the
`*` route. Module pages must keep working under that rule — never
assume enablement in the component, let the API 404.

`PrintButton` and `PrintBatchButton` sit in the slots `{entity}.form.actions`
and `{entity}.list.row_actions`, so they are on every record type and show
nothing until `formats/choices` names a format. Both open `PrintDialog`; the
state of the print (`usePrint`) belongs to the button, so it survives closing
the dialog. When `printing.render` is unavailable, `PrintButton` prints the page
of `.../formats/{id}/html` from a hidden frame without scripts
(`browserPrint.ts`), and `PrintBatchButton` is not there.

A template that does not fit the document refuses the preview and the browser
page with a 400 and `details.reason` = `template_error`. The Print window
words that in the person's language; only the editor shows the technical text,
which the API gives to nobody else.

All requests go through `callModuleRoute` of `@justerp/engine`.
