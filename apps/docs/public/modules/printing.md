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
broken template) instead of failing silently. After about a minute and a
half without a result the page stops asking and says so; the print goes on
in the background, and **Check again** asks about the same print.

The file is named after the type and the name of the record, in the language of
the document: `Sales Invoice INV-2026-00012.pdf`. Characters that a file system
refuses become spaces.

Every print ends, one way or the other:

| What you read                               | What happened, and what helps                                                                                                                                        |
| ------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| The print format does not fit this document | The template uses something the document does not have. Correct it in the editor.                                                                                    |
| The print took too long                     | Rendering passed its time limit. Print fewer documents at once, or simplify the format.                                                                              |
| The print needs too much memory             | The document, or the batch, is too large or its images are. Print fewer documents at once, or simplify the format.                                                   |
| The program that makes the PDF stopped      | It crashed on this document. Try again; if it happens again, simplify the format.                                                                                    |
| PDF printing is not set up                  | The server has no PDF backend or no file storage. See [Limits](#limits).                                                                                             |
| The file could not be made or stored        | Three attempts failed (two for a batch), usually because the file storage was out of reach. Try again in a few minutes.                                              |
| The print waited too long or was stopped    | No worker took it for 30 minutes, or the worker died: check that the worker runs. Or a person was anonymized meanwhile, or the module was switched off. Print again. |

A failed or stuck print never blocks the document: printing it again starts a
new one.

What the PDF contains is exactly what you are allowed to see: rows you
cannot read never render, and fields hidden from you are left out — in
single prints, browser HTML, lists, and batches alike. Printing needs
both `read` and `print` on the record. A link to another tenant's
document reads as not found. Every queued print writes the print log
(Administration / Print Log, Tenant Admin): who printed which document,
with which format and version, as PDF or HTML.

A finished file is for the person who printed it, and for Tenant Admins. When
you ask for it later, your rights are checked again: after you lose access to
the document, to one of the fields on it, to a linked record it names, or the
`print` right, the file is no longer found.

## Managing formats (Tenant Admin)

Open **Administration / Print Formats**. Each format belongs to one
entity (for example `crm.Customer`) and carries a title, the Jinja HTML
template, optional header and footer HTML, the paper geometry, and two
flags:

- **Default for entity** — the format the Print button uses. Only one
  format per entity is the default; marking a new one clears the old, also
  through the API. If somebody else does the same at that moment, you are asked
  to reload and try again.
- **Disabled** — hidden from printing until re-enabled. Disabling never
  deletes history: queued jobs still finish.

A title is unique among the formats of one entity. You may change it at any
time, and it is free again once the format is deleted. A format stays with its
entity: to print another one, create a format for it.

Formats shipped with a module (badged **Module format**) follow the
customization layering rule: you cannot delete them, but you may rename,
edit or disable them, or save an edited copy under your own title. A module
update adds formats that are new in the module and changes none you have,
renamed ones included. When you already use the title of a new one, it arrives
as "Title (2)".

The formats of the modules share one look and print in the language of the
document's company, else the workspace's (English or Hungarian; other languages
get English texts). Amounts are the stored ones with all their digits, nothing
is calculated while printing, and a value that is missing or that you may not
see takes its label with it. A linked customer, item or order is printed with its
title, and is left out when you may not read that record. Taxes are listed from
the lowest rate to the highest.

| Module     | Formats                                                                         |
| ---------- | ------------------------------------------------------------------------------- |
| Invoicing  | [Sales invoice, purchase invoice (internal)](./invoicing.md#printing)           |
| Payments   | [Payment receipt](./payments.md#print-a-receipt), or voucher for a payment made |
| Sales      | [Quotation, sales order, delivery note](./sales.md#printing)                    |
| Purchasing | Purchase order, purchase receipt                                                |

Creating a format needs only an entity and a title; the template starts
blank. A Tenant Admin alone can create, edit, and delete formats —
members can read and, with read access to the record, print.

## Lists, batches, and browser print

- **Lists** print the current list view — its filters, sort, and visible
  columns — as a table with repeating headers. A column with links shows the
  titles of the records you may read. Large lists are bounded
  (500 rows): beyond that, narrow the filters and print again.
- **Batches** print many selected documents at once: one combined PDF,
  or one PDF per document packed as a ZIP. The files in the ZIP have the names of
  their records; a second one with the same name gets `(2)`. A PDF in the ZIP looks like the
  print of that document alone, in the same language and with its own header and
  footer; a combined PDF has the header and footer of its first document, and each
  document its own `DRAFT` or `CANCELLED`. Batches
  run as worker jobs
  with progress (`done` of `total`); the button polls the status and
  downloads the finished file. 500 documents queue immediately and
  render in chunks without blocking the page.
- **Browser print** renders the same snapshot as printable HTML in a
  new flow instead of a PDF download.

## Versions

Every change to what a format prints makes a new, immutable version: the
title, the template, all four header and footer texts, the paper size, the
margins, the page numbers and the watermark. It does not matter where the
change was made: in the editor, in the record's form, by a module or through
the API. **Default** and **Disabled** are not part of a version.

The editor lists versions newest-first. Restoring copies everything the old
version holds forward as a new version — history is never rewritten. If another
format took the old title in the meantime, the restore is refused; rename that
one first.

Each PDF records the format and the version it was asked with, and uses that
version, even when the format is changed or deleted while the print waits.

## The editor

Opening a format shows the template on the left and a **live preview**
on the right. The preview renders sample data through the real
template engine into a sandboxed frame: scripts can never run there, and
the HTML is scrubbed before it is shown. Editing re-renders
automatically; **Refresh** re-renders on demand.

The **Variables** card lists every `{{ doc.* }}` field the entity
offers — click one to insert it at the caret. Besides `doc`, templates
see `format` (title, entity, template version), `tenant` (id, name), `texts`
(the words of the shipped formats in the language of the document, such as
`texts.due_date`), `titles` (the titles of the linked records), and `theme`: the tenant — or the document company's — brand tokens
(`theme.colors.primary`, `theme.colors.primary-foreground`,
`theme.colors.highlight`, `theme.colors.highlight-foreground`) plus
the logo as a `theme.logo` data URI (`null` when no logo is uploaded),
so letterheads stay consistent with the screen. Useful filters:

- `{{ doc.posting_date|format_date }}` — dates in `YYYY-MM-DD` (pass a
  second argument for another shape, for example `"%d.%m.%Y"`).
- `{{ doc.total|format_number(2) }}` — thousands separators, two decimals;
  `format_number(none)` keeps the digits of the value.
- `{{ doc.total|format_currency(doc.currency) }}` — with a currency symbol. A
  stored amount keeps all its digits (a price of `0.0035` stays that); a number
  the template calculated is rounded to the currency.
- `{{ titles[doc.customer] }}` — the title of a linked record; `{{ doc.customer }}`
  is only its internal id. `titles` has no entry for a record that you may not read,
  so write `{% if doc.customer|default('') in titles %}…{% endif %}` around it.
- `{{ doc.notes|default('') }}` — a field that the person who prints may not
  see. An empty field prints nothing by itself, but a name that does not exist or
  is hidden stops the print, so that a misspelled field is noticed. Guard a block
  with `{% if doc.notes|default('') %}…{% endif %}`; `{{ doc.notes|default('–', true) }}`
  prints a dash for an empty field.
- `{% for tax in doc.tax_breakdown|by_number('rate') %}` — rows in the order of a
  number. `sort` compares the stored numbers as text and puts 27 before 5.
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
the running header/footer. Drafts of documents that can be submitted
watermark `DRAFT` and cancelled ones `CANCELLED` (toggle per format); a customer
or an item has no draft. The page number and the watermark are in the language of
the document. The shipped formats also say in a line of text that a document is
cancelled.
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

- One render per person, document, format, and version: asking twice reuses
  your running or finished job instead of rendering twice. Editing the record
  or the template starts a fresh job, and so does a change of the fields you
  may read or of the title of a linked record.
- Finished PDFs download from a link that expires after five minutes; asking
  for the job again gives a new one.
- What a print shows is kept only until the print ends, and never in the change
  history. That takes at most about 40 minutes while the worker and the
  scheduler run; when they are down, it waits until they are back. The finished
  PDF stays in the file storage, a failed print leaves no file there.
- PDF rendering needs file storage configured by the operator; when it
  is missing, printing reports itself unavailable instead of queueing
  jobs that can never finish.
- PDF typesetting needs the Pango system library plus the `weasyprint`
  Python package: `erp build` installs both for selected
  modules only (`system_dependencies: {debian: [libpango-...]}` plus the
  pinned `weasyprint` requirement). A machine without Pango degrades
  `printing.render` to unavailable (the API answers `503` and names the missing
  library in `details.reason`) instead of failing; set
  `PRINTING_PDF_BACKEND=test-double` for development without Pango.
- Every print is made in a process of its own, which is stopped when it goes
  too far, so one heavy document cannot stop the others:

  | Step                        | Time                                            | Memory  | Result               |
  | --------------------------- | ----------------------------------------------- | ------- | -------------------- |
  | Fill in the template        | 10 seconds                                      | 512 MiB | 1 million characters |
  | Make the PDF                | 2.5 minutes for a print, 13 minutes for a batch | 2 GiB   | 200 MB               |
  | Clean the HTML of a preview | 10 seconds                                      | 512 MiB | 20 MB                |

- Three of these processes run at once in each worker and each API container, and
  one for each tenant. A preview that finds no place within 3 seconds says so;
  a print waits for its turn.
- A normal document takes about 200 MiB, a batch of 500 invoices over 1 GiB. The
  worker makes one print at a time, so give its container room for one PDF. The
  API needs up to 512 MiB for each place. On a small server, lower
  `PRINTING_PDF_MEMORY_MB` or `CHILD_PROCESSES`
  ([Configuration](../deployment/self-hosting.md#configuration)).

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

A module can ship formats of its own through the `printing.formats` service.
Each has a `key` that never changes; it is how an update finds the format after
the tenant renamed it:

```python
await service.ensure_defaults(
    connection,
    tenant_id=tenant_id,
    formats=[
        {
            "key": "sales.quotation.standard",
            "entity_key": "sales.Quotation",
            "title": "Standard Quotation",
            "layout": {
                "heading": "texts.quotation",
                "party": {"label": "texts.customer", "field": "customer", "kind": "link"},
                "facts": [
                    {"label": "texts.valid_until", "field": "valid_until", "kind": "date"},
                ],
                "lines": {
                    "field": "lines",
                    "columns": [
                        {"label": "texts.item", "field": "item", "kind": "link"},
                        {"label": "texts.quantity", "field": "qty", "kind": "number"},
                    ],
                },
                "totals": [
                    {"label": "texts.grand_total", "field": "grand_total", "kind": "money"},
                ],
            },
        }
    ],
)
```

A `layout` says what the document shows; Printing makes the template from it, so
your document looks like all others. A field with `"kind": "link"` prints the title
of the linked record, never its id. Its texts are Printing's own and the
`<module>.print.*` keys of your module's catalog (`sales.print.quotation` is
`texts.quotation`). Give `template`, `header_html` and `footer_html` instead of
`layout` for a page of your own, for example one that your country prescribes.

Call it in `on_install` and `on_upgrade`, and provide the same list as
`print_formats.<module>`, so that a tenant who enables Printing later gets the
formats too:

```python
ctx.services.provide("print_formats.sales", DEFAULT_FORMATS)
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
