---
title: Print formats
sidebar_position: 3
---

Print formats turn any record — a customer, an invoice, a delivery note —
into a PDF. A Tenant Admin designs the layout once as Jinja-flavoured
HTML, with paper size, orientation, margins, letterhead variants, and a
repeating header and footer; anyone with read and print access to the
record can then print it. Rendering runs in the background worker, so
large documents never block the page, and the finished PDF downloads
from a short-lived link.

## Printing a document

Entity forms that offer printing show a **Print** button. Clicking it
renders the record through the entity's default format and downloads
the PDF when the background job finishes — a few seconds for a normal
document. If the job fails, the button names the cause (for example a
broken template) instead of failing silently.

What the PDF contains is exactly what you are allowed to see: rows you
cannot read never render, and fields hidden from you are left out — in
single prints, browser HTML, lists, and batches alike. Printing needs
both `read` and `print` on the record. A link to another tenant's
document reads as not found. Every queued print writes the print log
(Administration / Print Log, Tenant Admin): who printed which document,
with which format and version, as PDF or HTML.

## Managing formats (Tenant Admin)

Open **Administration / Print Formats**. Each format belongs to one
entity (for example `crm.Customer`) and carries a title, the Jinja HTML
template, optional header and footer HTML, the paper geometry, and two
flags:

- **Default for entity** — the format the Print button uses. Only one
  format per entity is the default; marking a new one clears the old.
- **Disabled** — hidden from printing until re-enabled. Disabling never
  deletes history: queued jobs still finish.

Formats shipped with a module (badged **Module format**) follow the
customization layering rule: you cannot delete them, only disable them
or save an edited copy under your own title. Your copy keeps working
when the module updates its template.

Creating a format needs only an entity and a title; the template starts
blank. A Tenant Admin alone can create, edit, and delete formats —
members can read and, with read access to the record, print.

## Lists, batches, and browser print

- **Lists** print the current list view — its filters, sort, and visible
  columns — as a table with repeating headers. Large lists are bounded
  (500 rows): beyond that, narrow the filters and print again.
- **Batches** print many selected documents at once: one combined PDF,
  or one PDF per document packed as a ZIP. Batches run as worker jobs
  with progress (`done` of `total`); the button polls the status and
  downloads the finished file. 500 documents queue immediately and
  render in chunks without blocking the page.
- **Browser print** renders the same snapshot as printable HTML in a
  new flow instead of a PDF download.

## Versions

Every save pins an immutable version. The editor lists versions
newest-first; restoring copies an old version forward as a new version
— history is never rewritten, and each PDF records the format id and
the version it rendered from. Tenant copies survive module upgrades:
upgrades only add missing module formats, never touch yours.

## The editor

Opening a format shows the template on the left and a **live preview**
on the right. The preview renders sample data through the real
template engine into a sandboxed frame: scripts can never run there, and
the HTML is scrubbed before it is shown. Editing re-renders
automatically; **Refresh** re-renders on demand.

The **Variables** card lists every `{{ doc.* }}` field the entity
offers — click one to insert it at the caret. Besides `doc`, templates
see `format` (title, entity, template version), `tenant` (id, name),
and `theme`: the tenant — or the document company's — brand tokens
(`theme.colors.primary`, `theme.colors.primary-foreground`,
`theme.colors.highlight`, `theme.colors.highlight-foreground`) plus
the logo as a `theme.logo` data URI (`null` when no logo is uploaded),
so letterheads stay consistent with the screen. Useful filters:

- `{{ doc.posting_date|format_date }}` — dates in `YYYY-MM-DD` (pass a
  second argument for another shape, for example `"%d.%m.%Y"`).
- `{{ doc.total|format_number(2) }}` — thousands separators.
- `{{ doc.total|format_currency(doc.currency) }}` — with a currency symbol.
- `{{ doc.notes|default('') }}` — optional fields. Misspelled names
  fail loudly in the preview instead of printing blank, so wrap
  optional fields with `default` and guard blocks with
  `{% if doc.notes|default('') %}…{% endif %}`.
- `{{ doc.name|barcode }}` — a real Code 128 barcode (ISO/IEC 15417,
  automatic subsets, check digit) as inline SVG. Printable ASCII only.
- `{{ doc.url|qrcode }}` — a real QR Model 2 code as inline SVG
  (error correction `M` by default; pass `"L"`, `"Q"`, or `"H"`, for
  example `{{ doc.url|qrcode("H") }}`). Any text up to the byte cap,
  including accented characters.
- Both draw static shapes with no network or file access. Values are
  escaped into the SVG title only, inputs past 200 UTF-8 bytes are
  rejected, and the SVG survives the preview and PDF sanitizers.

Templates are tenant-editable, so the engine treats them as hostile:
private internals, file includes, and unbounded loops are rejected or
cut off, and output past one megabyte never renders. The same rules
protect the worker that renders the final PDF.

## Paper and pages

Paper sizes are `A3`, `A4`, `A5`, `Letter`, `Legal`, and `Custom` (with
50–2000 mm dimensions), in portrait or landscape, with 0–100 mm
margins. The header and footer repeat on every printed page; the body
flows between them. Table headers repeat and rows stay together across
page breaks. Page numbers read “Page X of Y” through CSS paged media
(toggle per format). First-page header/footer variants act as the
letterhead: set them once per format and every later page falls back to
the running header/footer. Draft documents watermark `DRAFT` and
cancelled ones `CANCELLED` from `docstatus` (toggle per format).
Letterhead colours should come from the tenant
[theme](../administration/themes.md) tokens (and `theme.logo` for the
mark) so print and screen stay consistent.

## What the renderer may load

Nothing by URL. Templates are tenant-editable and therefore hostile:
the worker never fetches `http(s)`, `ftp`, or `file` URLs and never
reads local files — images, stylesheets, `@import`, `@font-face`, and
non-`data:` CSS `url()` references are all dropped or refused before
and during typesetting, so a hostile template degrades to a missing
image instead of a request. Logos and illustrations arrive as `data:`
image URIs pasted into the template (at most 2 MiB each). There is no
attachment picker that resolves at render time: resolution would need
storage access inside the render sandbox, so pasting the `data:` URI
is the whole mechanism.

## Limits

- One render per document, format, and version: asking twice reuses the
  running or finished job instead of rendering twice. Editing the record
  or the template starts a fresh job.
- Finished PDFs download from a link that expires after an hour.
- PDF rendering needs file storage configured by the operator; when it
  is missing, printing reports itself unavailable instead of queueing
  jobs that can never finish.
- PDF typesetting needs the Pango system library plus the `weasyprint`
  Python package: `erp build` installs both for selected
  modules only (`system_dependencies: {debian: [libpango-...]}` plus the
  pinned `weasyprint` requirement). A machine without Pango degrades
  `printing.render` to unavailable with a clear reason (the API answers
  `503` naming the missing library) instead of failing; set
  `PRINTING_PDF_BACKEND=test-double` for development without Pango.
- Every render runs in a killable child process with CPU, memory, and
  output caps (10 s wall clock, 1 MiB output). A runaway template is
  killed and reported — it cannot slow the API or the worker.

## For module authors

Entity owners wire printing through their own frontend module's
`actions` — the printing module never references another module's
entity. The documented `PrintButton` component (`@justerp/module-printing`)
lists the entity's formats, renders through the default, polls the job,
and downloads the PDF:

```tsx
import { PrintButton } from "@justerp/module-printing";

defineFrontendModule({
  name: "crm",
  actions: [
    {
      entity: "crm.Customer",
      label: "Print",
      placement: "form.menu",
      feature: "printing.render",
      run: (doc) => openPrintDialog(doc),
    },
  ],
});
```

Render `PrintButton` with `{ entity: "crm.Customer", documentId: doc.id }`
in the dialog the action opens. Gate the action on the
`printing.render` feature so it hides — not breaks — where printing is
unavailable. Backend modules need nothing: any entity with `read` and `print`
grants is printable through `POST /api/v1/m/printing/formats/{id}/render`
(single PDF), `POST /api/v1/m/printing/lists/render` (list table), and
`POST /api/v1/m/printing/batches/render` (combined PDF or ZIP). The
`PrintBatchButton` component (`@justerp/module-printing`) queues batches
with progress toasts: `PrintBatchButton({ entity, documentIds, mode })`.
See the [API reference](../api-reference/paths.md) and the internal
[printing notes](/internal/api/printing) for the sandbox rules,
the job contract, and the PDF backend interface.
