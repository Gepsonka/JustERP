---
title: Tenant language settings
sidebar_position: 11
---

Tenant admins control which languages their tenant speaks: the default
language, an optional restriction of the allowed languages, per-language
labels, and overrides for any string. Everything is tenant-scoped —
another tenant never sees or inherits your settings.

Hungarian (`hu`) ships as a **beta machine-assisted first draft pending
native-speaker review**. It is selectable and complete key-for-key, but
it is not presented as natively reviewed yet. The full list is English,
Spanish, French, German, Hungarian, Portuguese (Brazil), Chinese
(Simplified) and Japanese.

## Resolution order

The render language resolves user language, then **tenant default
language**, then the request's `Accept-Language`, then English. An empty
tenant default means "no opinion": the browser language applies until an
admin chooses.

## Default language and allowed languages

View the current settings at `GET /api/v1/tenants/current`. Tenant admins
change them at `PATCH /api/v1/tenants/current`:

```bash
curl -X PATCH "$API/api/v1/tenants/current" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"default_language": "de", "allowed_languages": ["de", "en"]}'
```

- `default_language` — a supported language code (`en`, `de`, `hu`,
  `pt-BR`, `zh-Hans`, …), or `null` for no opinion. An explicit `"en"`
  beats a German browser; `null` follows it.
- `allowed_languages` — the languages members may pick, or `null` for
  every supported language. The default must be inside the list.
  Members whose stored language falls outside the list render in the
  tenant default instead.

## Per-language labels and string overrides

Labels, option values and view text resolve from catalogs keyed by
metadata path (for example `crm.Customer.fields.customer_name.label`),
with the source text as the default. A tenant admin overrides any of
them per language with a **string override**:

```bash
curl -X POST "$API/api/v1/meta/string-overrides" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"target": "crm.Customer.fields.customer_name.label",
       "language": "de", "value": "Mandantenname"}'
```

`target` is a metadata label path or a catalog key such as
`shell.nav.home` — a tenant admin can override any string for their own
tenant only. Overrides are display text: they can never loosen module
constraints, and deleting the row restores the catalog text. Listing and
deleting go through `GET` and `DELETE /api/v1/meta/string-overrides`.

## Country and document defaults

The kernel **Company** entity carries the tenant's **Country**,
**Language** and **Currency**. The country selects an installed and
tenant-enabled country pack (for example Hungary). Consumed today:

- default Company language and currency (blank fields only; explicit
  values win);
- default document currency when the request omits/blanks it, after the
  tenant's explicit Invoice Settings base currency and the company's Currency
  (explicit > company > pack > USD); while Invoice Settings stores no explicit
  base the same order gives the ledger base, so creating the lazy settings row
  does not change it. A posting stores it, after which the country no longer
  moves it
  ([choosing the base currency](./invoicing.md#choosing-the-base-currency));
- default tax country on new invoices when omitted;
- the party tax-id label/pattern/hint (invoice tax number is validated
  against the pack, with a field error);
- the suggested tax provider while Tax Settings has no explicit choice
  (an auto-created row stores an empty provider; saving `simple` makes it
  explicit and wins);
- the web Company country picker and invoice tax-number hint;
- the hint on the [Company](./company.md) form when its tax number is missing or
  malformed.

CLDR supplies date/number formats and the first weekday. Address and
fiscal-year shapes remain module-local; they are not part of the kernel
country contract yet. `GET /api/v1/countries` lists the packs this build
registers with the tenant availability verdict;
`GET /api/v1/countries/{code}` returns one. A minimal build returns an
empty list and changes nothing. A pack disabled for the tenant fills no
Company/document defaults and does not validate that tenant's tax ids.

## Time zone

A company can have a **Time zone**, such as `Europe/Budapest`. It applies to
everybody who has not set one in their own profile, and to work without a
person: scheduled jobs, service accounts and the numbers and dates of what they
create. A person uses the zone of their default company, or of the first company
of the tenant. While the company has none, people see the time of their device,
and work without a person uses UTC. Set it for the business day to be right at
night: an invoice that a job makes at 00:30 in Budapest is dated the day before
in UTC.

The abbreviations `CET`, `EET`, `MET` and `WET` are refused: they do not say whether
summer time applies. Choose a city instead.

Changing it changes what is shown from then on, never what is stored.

## Money display

A display never hides stored precision. Whole amounts use CLDR's display
scale (`302 Ft`), while fractional amounts use the currency's storage
scale (`301,50 Ft`, `0,40 Ft`); EUR keeps two places and JPY none. The
kernel formatter, web `Intl` and print templates apply the same rule.

## Custom fields

Tenant custom fields carry one label today; per-language labels ride the
same string-override mechanism (`<entity>.fields.<name>.label`), and the
field manager UI gains per-language editing as the admin screens are
converted to the catalog (tracked per slice, not in this release).
