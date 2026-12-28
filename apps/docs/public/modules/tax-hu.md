---
title: Hungary VAT (ÁFA)
sidebar_position: 14
---

The optional **Hungary VAT** pack (`tax_hu`) provides Hungarian VAT
(ÁFA) rates and categories to the kernel tax engine. It is a country
pack, not an accounting localization: the rates, the invoice tax lines
and the ledger posting are included, while the Hungarian chart of
accounts, NAV Online Számla reporting and EKÁER are future work. The pack
also implements the kernel country pack hook for Hungary (issue #64):
Hungarian language/locale, HUF with no fillér in display but two stored
minor units, Monday-first weeks, four-digit postal codes, adószám
validation and a 1 January fiscal-year default.

Enable **Hungary VAT** in the Apps catalog, then open **Accounting →
Tax Settings** and choose **Hungary VAT (ÁFA)** as the active provider.
The built-in **Simple percentage** provider stays the default when no
country pack is selected, so a tenant that bills outside Hungary is
unaffected.

## What an invoice calculates

A sales or purchase invoice line names a **Tax category**:

| Category          | Meaning                                                                  | Rate used           |
| ----------------- | ------------------------------------------------------------------------ | ------------------- |
| `standard`        | Standard VAT                                                             | 27%                 |
| `reduced18`       | Reduced rate                                                             | 18%                 |
| `reduced5`        | Reduced rate                                                             | 5%                  |
| `zero`            | Zero-rated VAT                                                           | 0%                  |
| `exempt`          | Small business exemption (alanyi adómentes, AAM)                         | 0%, reason stored   |
| `exempt_activity` | Exempt activity, such as teaching or health care (tárgyi adómentes, TAM) | 0%, reason stored   |
| `reverse_charge`  | Reverse charge (fordított adózás)                                        | 27%, buyer accounts |
| `intra_eu`        | Intra-EU supply                                                          | 0%, reason stored   |
| `export`          | Export                                                                   | 0%, reason stored   |

### The reason on the invoice

Every category without charged VAT has a reason, which is stored with the
invoice and printed on it:

| Category          | In Hungarian                  | In English                         |
| ----------------- | ----------------------------- | ---------------------------------- |
| `exempt`          | Alanyi adómentes (AAM)        | Small business VAT exemption (AAM) |
| `exempt_activity` | Tárgyi adómentes (TAM)        | VAT-exempt activity (TAM)          |
| `reverse_charge`  | Fordított adózás              | Reverse charge                     |
| `intra_eu`        | Közösségen belüli értékesítés | Intra-EU supply                    |
| `export`          | Export                        | Export                             |

- It is written in the language of the invoice, which is the language of
  your company.
- A submitted invoice keeps the reason it was issued with.
- To print a text of your own, fill in **Exemption reason** in **Tax
  Categories**. It is printed as you wrote it, in every language. Empty it
  to go back to the standard text.
- The code and the treatment of a seeded category can't be changed. Add a
  category of your own for another case.

AAM and TAM are codes of the Hungarian tax authority (NAV), from the
interface specification of its Online Számla system. AAM is for a seller
who chose the exemption for small businesses; TAM is for what is exempt by
its nature, such as teaching or health care. Ask your accountant which one
applies to you.

Leave the category empty to use the pack's **Default category**
(Hungarian VAT Settings, seeded as `standard`). The default can also
change from the party data: an exempt party uses `exempt`, a business
party in another EU country with a tax number uses `intra_eu`, and a
party outside the EU uses `export`. An explicit line category always
wins.

The line **Tax rate %** is an optional override. Leave it empty to use
the rate valid on the posting date; enter a percentage only when the
tenant allows it (Hungarian VAT Settings → **Allow line rate override**).
A blank override is omitted from the request, never sent as zero, so
the category rate applies.

## Tax breakdown and posting

Every draft save recomputes the tax on the server and stores one child
row per distinct tax code (code, category, rate, taxable base, tax
amount, account, reverse-charge flag and exemption reason). The invoice
form shows those rows in read-only **Tax breakdown**. Submitting posts
the ledger from exactly those rows:

- sales VAT credits the output VAT account;
- purchase VAT debits the input VAT account;
- a reverse-charge purchase debits input VAT **and** credits output VAT
  for the self-assessed amount, without adding it to the supplier
  total.

The VAT accounts come from Hungarian VAT Settings first, then Invoice
Settings, then the seeded chart's tax accounts. A missing account
refuses the submit before anything posts.

## Validity and history

Rates are data, not code. Each rate row has **Valid from** and an
optional **Valid to**. To change a rate, close the old row and add the
next one; a document dated in the old range keeps the old rate. A
submitted invoice keeps its stored tax rows forever, even if the rate
or the active provider changes later. The pack seeds 27%, 18%, 5%, 0%
and the two exempt, the reverse-charge, intra-EU and export categories on
install; every seeded row is marked **Seeded** and can be inspected in
**Accounting → Tax Rates** and **Tax Categories**.

## Country pack defaults

**Accounting → Companies** (the kernel Company) is where the tenant
chooses **Country: HU**, optionally **Language: hu** and **Currency:
HUF**. The pack fills blanks, never explicit values, and new invoices use
HUF/HU when the request omitted them — unless the tenant's Invoice
Settings base currency is explicit (explicit > settings > company > pack). The
Company country picker is fed by `GET /api/v1/countries`: all ISO
countries remain selectable, and an available pack is listed first with
its badge. The catalog and Tax Settings UI are
also available in Hungarian (beta, machine-assisted first draft pending
native review); see [Country packs](../authoring/country-packs.md).

## Future work

- Hungarian chart of accounts and account numbering.
- NAV Online Számla real-time invoice reporting.
- EKÁER transport reporting.
- Hungarian withholding and other special regimes.
- Further country packs through the same kernel interface.

See [Tax settings](../administration/tax.md) for configuration and
[Writing a tax country pack](../authoring/tax-engine.md) for the
provider contract.
