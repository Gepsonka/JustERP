---
title: Hungary VAT (ÁFA)
sidebar_position: 14
---

The optional **Hungary VAT** pack (`tax_hu`) provides Hungarian VAT
(ÁFA) rates and categories to the kernel tax engine. It is a country
pack, not an accounting localization: the rates, the invoice tax lines
and the ledger posting are included, while the Hungarian chart of
accounts, NAV Online Számla reporting, EKÁER and Hungarian translations
are future work (the chart is ticket #64).

Enable **Hungary VAT** in the Apps catalog, then open **Accounting →
Tax Settings** and choose **Hungary VAT (ÁFA)** as the active provider.
The built-in **Simple percentage** provider stays the default when no
country pack is selected, so a tenant that bills outside Hungary is
unaffected.

## What an invoice calculates

A sales or purchase invoice line names a **Tax category**:

| Category         | Meaning                           | Rate used           |
| ---------------- | --------------------------------- | ------------------- |
| `standard`       | Standard VAT                      | 27%                 |
| `reduced18`      | Reduced rate                      | 18%                 |
| `reduced5`       | Reduced rate                      | 5%                  |
| `zero`           | Zero-rated VAT                    | 0%                  |
| `exempt`         | Exempt (tárgyi adómentes / AAM)   | 0%, reason stored   |
| `reverse_charge` | Reverse charge (fordított adózás) | 27%, buyer accounts |
| `intra_eu`       | Intra-EU supply                   | 0%, reason stored   |
| `export`         | Export                            | 0%, reason stored   |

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
and the exempt, reverse-charge, intra-EU and export categories on
install; every seeded row is marked **Seeded** and can be inspected in
**Accounting → Tax Rates** and **Tax Categories**.

## Future work

- Hungarian chart of accounts and account numbering (ticket #64).
- NAV Online Számla real-time invoice reporting.
- EKÁER transport reporting.
- Hungarian withholding and other special regimes.
- Further country packs through the same kernel interface.

See [Tax settings](../administration/tax.md) for configuration and
[Writing a tax country pack](../authoring/tax-engine.md) for the
provider contract.
