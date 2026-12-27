---
title: Company details
sidebar_position: 7
---

What your company says about itself on its documents. Open **Company** and fill
in what applies:

| Field                                  | For example                   |
| -------------------------------------- | ----------------------------- |
| Address, postal code, city and country | Fő utca 1., 1011 Budapest, HU |
| Tax number                             | 12345676-2-41                 |
| VAT ID, for trade within the EU        | HU12345676                    |
| Registration number                    | 01-09-123456                  |
| Email, phone, website                  | hello@example.com             |

All of it is optional, and only a tenant admin can change it. [Service
accounts](./service-accounts.md) can't open the company; the details on an
invoice they read with the invoice. The logo belongs
to the [theme](./themes.md).

After you save, the form says what your invoices will lack: a missing address or tax number,
or a tax number that does not look like one of your country. These
are hints, not errors. The shape of the tax number is known for countries with
an enabled country pack, such as [Hungary](../modules/tax-hu.md).

An invoice stores these details when it is submitted. Changing them here never
changes a submitted invoice, see [what an invoice
keeps](../modules/invoicing.md#what-an-invoice-keeps). A tenant with several
companies uses the oldest one.
