---
title: Print formats
sidebar_position: 3
---

Print formats turn any record — a customer, an invoice, a delivery note —
into a PDF. A Tenant Admin designs the layout once as Jinja-flavoured
HTML, with paper size, orientation, margins, and a repeating header and
footer; anyone who can read the record can then print it. Rendering runs
in the background worker, so large documents never block the page, and
the finished PDF downloads from a short-lived link.

## Printing a document

Entity forms that offer printing show a **Print** button. Clicking it
renders the record through the entity's default format and downloads
the PDF when the background job finishes — a few seconds for a normal
document. If the job fails, the button names the cause (for example a
broken template) instead of failing silently.

What the PDF contains is exactly what you are allowed to see: rows you
cannot read never render, and fields hidden from you are left out. A
link to another tenant's document reads as not found.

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

## The editor

Opening a format shows the template on the left and a **live preview**
on the right. The preview renders sample data through the real
template engine into a sandboxed frame: scripts can never run there, and
the HTML is scrubbed before it is shown. Editing re-renders
automatically; **Refresh** re-renders on demand.

The **Variables** card lists every `{{ doc.* }}` field the entity
offers — click one to insert it at the caret. Useful filters:

- `{{ doc.posting_date|format_date }}` — dates in `YYYY-MM-DD` (pass a
  second argument for another shape, for example `"%d.%m.%Y"`).
- `{{ doc.total|format_number(2) }}` — thousands separators.
- `{{ doc.total|format_currency(doc.currency) }}` — with a currency symbol.
- `{{ doc.notes|default('') }}` — optional fields. Misspelled names
  fail loudly in the preview instead of printing blank, so wrap
  optional fields with `default` and guard blocks with
  `{% if doc.notes|default('') %}…{% endif %}`.

Templates are tenant-editable, so the engine treats them as hostile:
private internals, file includes, and unbounded loops are rejected or
cut off, and output past one megabyte never renders. The same rules
protect the worker that renders the final PDF.

## Paper and pages

Paper sizes are `A4`, `A5`, `Letter`, and `Legal`, in portrait or
landscape, with 0–100 mm margins. The header and footer repeat on every
printed page; the body flows between them. Letterhead colours should
come from the tenant [theme](../administration/themes.md) tokens so
print and screen stay consistent.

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
unavailable. Backend modules need nothing: any entity with `read`
grants is printable through `POST /api/v1/m/printing/formats/{id}/render`.
See the [API reference](../api-reference/paths.md) and the internal
[printing notes](/internal/api/printing) for the sandbox rules,
the job contract, and the PDF backend interface.
