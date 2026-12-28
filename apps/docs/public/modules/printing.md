---
title: Print formats
sidebar_position: 3
---

Print formats turn any record — a customer, an invoice, a delivery note —
into a PDF. A Tenant Admin designs the layout once as Jinja-flavoured
HTML, with paper size, orientation, margins, letterhead variants, and a
repeating header and footer; anyone with read and print access to the
record can then print it, from the record or from a list. Rendering runs in the background worker, so
large documents never block the page, and the finished PDF downloads
from a short-lived link.

## Printing a document

A saved record shows a **Print** button when its record type has a print
format in use and you hold the `print` right on the record. You need no right
on the print formats themselves.

1. Choose **Print**. A window opens with a preview of the saved record.
   Changes you have not saved are not in it.
2. If there is more than one format, choose one. The default format comes
   first.
3. Choose **Download PDF**. The file downloads when the background job
   finishes, a few seconds for a normal document.

You may close the window meanwhile: the button shows how the print stands, and
the file still downloads as long as you stay on the record. If the print
fails, the window names the cause and offers **Try again**. After about a
minute and a half without a result the page stops asking and says so; the
print goes on in the background, and **Check again** asks about the same
print.

The language of a print is that of the document, else of its company, else of
your organization. It is not chosen in the window.

Where no PDF can be made (see [Limits](#limits)), the window offers **Print in
the browser** instead: the same page opens in the print window of your
browser, which can usually save it as a PDF too.

The file is named after the type and the name of the record, in the language of
the document: `Sales Invoice INV-2026-00012.pdf`. Characters that a file system
refuses become spaces.

Every print ends, one way or the other:

| What you read                               | What happened, and what helps                                                                                                                                                              |
| ------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| The print format does not fit this document | The template uses something the document does not have. Correct it in the editor.                                                                                                          |
| The print took too long                     | Rendering passed its time limit. Print fewer documents at once, or simplify the format.                                                                                                    |
| The print needs too much memory             | The document, or the batch, is too large or its images are. Print fewer documents at once, or simplify the format.                                                                         |
| The program that makes the PDF stopped      | It crashed on this document. Try again; if it happens again, simplify the format.                                                                                                          |
| PDF printing is not set up                  | The server has no PDF backend or no file storage. See [Limits](#limits).                                                                                                                   |
| The file could not be made or stored        | Three attempts failed (two for a batch), usually because the file storage was out of reach. Try again in a few minutes.                                                                    |
| The print waited too long or was stopped    | No worker took it for 30 minutes (3 hours for a batch), or the worker died: check that the worker runs. Or a person was anonymized meanwhile, or the module was switched off. Print again. |

A failed or stuck print never blocks the document: printing it again starts a
new one.

What the PDF contains is exactly what you are allowed to see: rows you
cannot read never render, and fields hidden from you are left out — in
single prints, browser HTML, lists, and batches alike. Printing needs
both `read` and `print` on the record; without them there is no Print
button. No right on print formats is needed: the formats of a record come with
it. The [shipped roles](../administration/permissions.md#the-roles-that-ship) can
print what they work with; a role of your own needs `print` on the record type. A link to another tenant's
document reads as not found. Every queued print writes the print log
(Administration / Print Log, Tenant Admin): who printed which document,
with which format and version, as PDF or HTML. Everybody else can read only
their own print jobs through the API, and nobody can create, change or delete
one there.

You find your finished prints later under [My files](../my-files.md).

A finished file is for the person who printed it, and for Tenant Admins. When
you ask for it later, your rights are checked again: after you lose access to
the document, to one of the fields on it, to a linked record it names, or the
`print` right, the file is no longer found. The same happens when a linked record
it names is deleted: print the document again.

## Managing formats (Tenant Admin)

Open **Administration / Print Formats**. Each format belongs to one
entity (for example `crm.Customer`) and carries a title, the Jinja HTML
template, optional header and footer HTML, the paper geometry, and two
flags:

- **Default for entity** — the format the Print window starts with. Only one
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

## Printing many records at once

Select rows in a list and choose **Print** in the bar that appears. The window
previews the first of them. Choose the format and what to download: one PDF
with all documents, or a ZIP file with one PDF each. The print goes on when you
clear the selection or open another page: the file downloads when it is ready,
and a message says so, or why it failed. A notice in your language, which leads to
[My files](../my-files.md), tells you too when the notifications module is on. The files in the ZIP have the names of
their records; a second one with the same name gets `(2)`. Both ways each document
looks like the print of that document alone: its own language, header, footer and
page numbers, and `DRAFT` or `CANCELLED` on each of its pages. The window counts the
finished documents while the worker makes them. If you may not print one of
the selected records, nothing is printed and the window says so.

This needs PDF printing: where only the browser can print, the bar has no
Print button. One request takes at most 500 documents.

The API can also print a list itself, with its filters, sort and columns, as a
table with repeating headers (`POST /api/v1/m/printing/lists/render`, at most
500 rows). A column with links shows the titles of the records you may read.
The app has no button for it.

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
- `{{ doc.approved_at|format_datetime }}` — a point in time on the clock of the
  person who prints, or of the company when a job prints. `time_zone` is the name
  of that zone, for example to write it beside the time. In a template that
  contains the word `UTC`, all times are in UTC instead, so that a format with
  `UTC` behind a time stays right. Remove the word to print local times.
- `{{ doc.total|format_number(2) }}` — thousands separators, two decimals;
  `format_number(none)` keeps the digits of the value.
- `{{ doc.total|format_currency(doc.currency) }}` — with a currency symbol. A
  stored amount keeps all its digits (a price of `0.0035` stays that); a number
  the template calculated is rounded to the currency.
- `{{ doc.subtotal|minus(doc.discount_total) }}` — the exact difference of two stored
  amounts, for example for `format_currency`.
- `{{ doc.company_country|country_name }}` — the name of a country code in the language
  of the document (`HU` is Hungary); anything else is printed as it is.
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
a draft or cancelled, with the watermark switched off too.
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
- A document may have about 2,000 lines, and the documents of one request 100 MB
  together. Above that you are asked to split the document or to select fewer. A
  record selected twice prints once.
- Finished PDFs download from a link that expires after five minutes; asking
  for the job again gives a new one.
- What a print shows is kept only until the print ends, and never in the change
  history. That takes at most about 40 minutes, for a batch about 3 hours, while
  the worker and the scheduler run; when they are down, it waits until they are back. The finished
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

- Two of these processes run at once in each worker and each API container. A
  preview that finds no place within 3 seconds says so; a print waits for its turn.
- A tenant has one single print and one batch or list in the making at a time; the
  next ones follow in order. So nobody waits for a colleague's batch to print one
  document. Tenants take turns, for batches and for single prints apart: whoever
  has nothing of that kind in the making comes first, however much another
  tenant asked for.
- Batches never take the last place of a worker, and neither do single prints. A
  worker with `CHILD_PROCESSES=1` has only one place, so there a single print
  waits for a batch.
- A batch that cannot be made in time is refused at once: more than about 45,000
  lines, or 30,000 with 500 documents. Print it in parts.
- A normal document takes about 200 MiB, a batch of 500 invoices about 1 GiB. A
  worker makes up to two at a time, one batch and one single print, so give its container
  room for two PDFs: 4 GiB for the largest. The API needs up to 512 MiB for each place. On a small server, lower
  `PRINTING_PDF_MEMORY_MB` or `CHILD_PROCESSES`
  ([Configuration](../deployment/self-hosting.md#configuration)).

## For module authors

A record type gets the Print button as soon as it has a format in use. No
module has to do anything for it, or know about printing: the printing module
adds its buttons to every form (`{entity}.form.actions`) and every list
(`{entity}.list.row_actions`), and asks
`GET /api/v1/m/printing/formats/choices` whether there is something to print.
Without the module, or with it disabled, the buttons are not there.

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

A document that stores names and addresses can print them too. `company` stands in the
head of the page in place of the name of the workspace, and `payment` under the totals:

```python
"company": {
    "label": "texts.seller",
    "field": "company_name",
    "address": {
        "street": ["company_address_line1", "company_address_line2"],
        "postal_code": "company_postal_code",
        "city": "company_city",
        "country": "company_country",
    },
    "fields": [{"label": "texts.tax_number", "field": "company_tax_id"}],
    "contact": ["company_email", "company_phone"],
},
"payment": {
    "title": "texts.payment_details",
    "when": "doc.docstatus|default(0) == 1",
    "fields": [{"label": "texts.iban", "field": "company_bank_iban"}],
},
```

`party` takes `address` and `contact` as well. A column with `"unit": "uom"` prints the
unit of the line beside the number. An amount in the base currency has the
kind `base_money`; it is printed when `doc.base_currency` is another one than
`doc.currency_code`. The kind `deduction` prints an amount with a minus, and
`"field": "subtotal", "less": "discount_total"` prints what is left after it. On the last
page, `totals`, `payment` and short `notes` stay together with at least one line.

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

Prints can also be asked for through the API:
`POST /api/v1/m/printing/formats/{id}/render` (one PDF),
`POST /api/v1/m/printing/batches/render` (many documents as a PDF or a ZIP)
and `POST /api/v1/m/printing/lists/render` (a list as a table).
See the [API reference](../api-reference/paths.md) and the internal
[printing notes](/internal/api/printing) for the sandbox rules,
the job contract, and the PDF backend interface.
