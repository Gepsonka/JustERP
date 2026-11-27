---
title: Tax settings
sidebar_position: 9
---

The tax engine is a kernel service. One provider
is active per tenant; country packs are optional modules and the
built-in **Simple percentage** provider is always available. This page
covers choosing a provider and configuring the Hungary VAT pack.

## Choosing the provider

Open **Accounting → Tax Settings** (the kernel `core.TaxSettings`
singleton) and set **Tax provider**:

| Provider code | Source                        | Behaviour                                              |
| ------------- | ----------------------------- | ------------------------------------------------------ |
| `simple`      | Kernel, always present        | Each line's own percentage; zero when no rate is given |
| `hu`          | Optional **Hungary VAT** pack | Hungarian categories and validity-dated rates          |

An empty value means `simple`. The settings form lists the providers in
the build and refuses an unknown code at save time. A country pack is
only usable when the module is enabled for the tenant: selecting `hu`
without enabling **Hungary VAT** is refused while saving Tax Settings,
and if the pack is disabled later an invoice save says to choose another
provider in Tax Settings instead of silently falling back.

The provider selection is per tenant, not per company or document.
Switching it affects drafts saved afterwards; submitted documents keep
the tax rows and voucher they posted. A country pack advertises a
suggested provider (`hu` for Hungary) through
`GET /api/v1/countries`; the suggestion is never applied over an explicit
Tax Settings choice.

## Hungary VAT settings

**Accounting → Hungarian VAT** holds the pack's per-tenant singleton:

| Setting                  | Purpose                                                              |
| ------------------------ | -------------------------------------------------------------------- |
| Default category         | Category used when a line is empty (`standard` when seeded)          |
| Allow line rate override | When off, an explicit line tax rate is refused                       |
| Output VAT account       | Credited by sales VAT; falls back to Invoice Settings then the chart |
| Input VAT account        | Debited by purchase VAT and reverse charge; falls back the same way  |

The account precedence for each tax row is: Hungarian VAT Settings,
Invoice Settings, then the first live enabled tax leaf of the matching
root type (Liability for output, Asset for input). A configured account
must be a live, enabled leaf; a missing account refuses the submit with
`tax_account` named. The invoice's own **Tax account** field still
overrides the primary side for compatibility.

## Rates and categories

**Accounting → Tax Rates** lists the validity-dated rates; **Tax
Categories** lists the statutory treatments and their exemption reason.
The pack seeds:

- 27% standard, 18% and 5% reduced, 0% zero;
- exempt (tárgyi adómentes / AAM), reverse charge (fordított adózás),
  intra-EU supply and export, each with a stored reason.

Every seed row carries **Seeded**, so it can be told apart from tenant
additions. To change a rate:

1. Set **Valid to** on the current row to the day before the change.
2. Add a new row with the same code and category, the new percentage and
   the change date as **Valid from**.

Documents dated inside the old range keep using the old row. Overlapping
ranges are refused with a field error, and seeded rows are read-only
except for closing their **Valid to**; editing a rate always creates a
new row. Rates, categories and settings are audited like every other
metadata document.

## Permissions

| Role              | Rights                                              |
| ----------------- | --------------------------------------------------- |
| Tenant Admin      | Read/write tax settings, rates and categories       |
| Invoicing Manager | Read the pack's settings, rates and categories      |
| Accounts Manager  | Read the pack's settings, rates and categories      |
| Invoicing User    | Reads the invoice tax breakdown through the invoice |

Only a Tenant Admin changes the provider or a tax rate. Invoice clerks
never need to open the rate tables.

## Rounding

Hungarian VAT is rounded per invoice line on the document currency's
own decimal places (JPY 0, KWD 3, EUR/HUF 2), using the currency's
rounding rule. The document tax total is the sum of the rounded line
taxes; the ledger distributes the base-currency tax total in whole cents
across the stored tax rows, so the voucher always balances.

## Future work

The Hungarian chart of accounts, NAV Online Számla,
EKÁER, withholding tax and tax returns/reports are not part of this
pack yet. They are planned as later localization work; the tax engine
interface already leaves room for them without changing invoice
documents.
