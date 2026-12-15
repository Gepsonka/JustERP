---
title: Translating JustERP
sidebar_position: 6
---

JustERP ships in English, Spanish, French, German, Hungarian, Portuguese
(Brazil), Chinese (Simplified) and Japanese, with more languages arriving
as community catalogs. Translating is files plus one registry entry — never
a code change.

## Hungarian (magyar) status

Hungarian is the second language of the finance application: the kernel,
the Phase 3 finance modules (`accounting`, `invoicing`, `payments`,
`sales`, `purchasing`, `reporting`, `compliance`) and the Hungary VAT
pack ship `hu` catalogs, including metadata labels, statement rows,
buttons, validation messages and date/number formats.

The Hungarian catalogs are a **machine-assisted draft**. Their
`_meta.provenance` says so, the language is marked **beta**, and they are
pending review by a native speaker. The translation policy below is
unchanged: a language is listed as fully supported only after native
review. Until then Hungarian is usable, any reviewer correction is a normal
catalog change, and every catalog (the kernel and each module that ships a
`hu.json`) is complete key-for-key with a Hungarian value for every key.
The values that still equal the English text (`erp i18n stats` reports
them as identical) are codes, symbols and example identifiers such as
`IBAN`, `Favicon`, `CUST-00001` or `loyalty_tier`, and a few words spelled the same in
both languages. ICU placeholders, plurals and selects are identical to
English.

Other languages for the finance modules (for example German beyond the
kernel catalog) remain future work.

## How translations work

- The kernel owns the language list and the kernel catalog
  (`packages/erp-core/src/erp_core/i18n/catalogs/<lang>.json`).
- Strings are [ICU MessageFormat](https://unicode-org.github.io/icu/userguide/format_parse/messages/)
  (`{name}`, `{n, plural, one {...} other {...}}`, `{g, select, …}`).
  Keep every `{placeholder}` exactly as-is, including the braces, and
  never translate the `_meta` block.
- English is the source. Every other catalog must hold exactly the same
  keys — no missing, no extra, no stale.
- Each catalog records its provenance in `_meta.provenance`. First drafts
  may be machine-assisted, but a language is only listed as supported
  once a native speaker has reviewed it.
- Metadata labels (entity titles, field labels, select options and view
  node labels) are catalog keys by metadata path, for example
  `accounting.Account.fields.account_code.label`. `erp i18n check`
  enforces that every metadata label in an installed module with a
  catalog has an English key and, for a complete language, a translation.
  It also parses every message with the shared ICU parser, compares the
  placeholder set to English, validates plural categories, and rejects
  empty/HTML values.
- Module user-facing errors carry a module-namespaced code such as
  `tax_hu.error.unknown_category`; the API resolves it through that
  module's catalog per request language and keeps the English source
  text as the fallback and in logs. Every coded error has a Hungarian text
  (the kernel `error.code.*` and `problem.*` keys and the **34 coded errors
  across the four finance modules**), but the coding itself is partial and
  explicit: **34 coded errors against about 259 `raise errors.*` sites in
  those modules**. The normal invoice/payment/posting/statement
  and tax-settings paths (amounts, currency/rate, closed period, missing
  account, over-allocation, tax category/rate, status transitions) are
  coded; rarer integration and data-shape branches still carry English
  source text. They have no catalog key to translate until they are coded,
  which is follow-up work, so they are not claimed as translated.

## Coverage

`erp i18n stats` is the source of the table below; rerun it after adding
keys. A catalog marked complete has exactly the English key set and warns
when too many values are still byte-identical to English. All Hungarian
catalogs are marked complete; the language itself stays **beta** until a
native speaker has reviewed it.

| Namespace  | English | Hungarian keys | Translated values | Notes                                      |
| ---------- | ------: | -------------: | ----------------: | ------------------------------------------ |
| kernel     |     947 |            947 |               936 | shell, auth, admin screens, catalog, theme |
| accounting |     194 |            194 |               192 | chart, statements, closing, labels         |
| invoicing  |     153 |            153 |               153 | invoice labels, conversions, errors        |
| payments   |     143 |            143 |               143 | payments, banks, reconciliation, errors    |
| tax_hu     |      28 |             28 |                28 | VAT labels and provider errors             |
| sales      |     105 |            105 |               105 | quotation, order, delivery labels          |
| purchasing |      63 |             63 |                63 | supplier, order, receipt labels            |
| reporting  |      98 |             98 |                94 | builder, dashboards, runs                  |
| compliance |      53 |             53 |                53 | exports and anonymization                  |
| inventory  |      42 |             42 |                42 | items, warehouses, stock entries           |
| masterdata |      45 |             45 |                45 | countries, currencies, units of measure    |
| crm        |      83 |             83 |                82 | customers, contacts, leads, opportunities  |

Spanish, French, German, Portuguese (Brazil), Chinese (Simplified) and
Japanese keep their existing kernel coverage; the finance modules are
English + Hungarian in this release.

## Add or improve a language

1. Copy `en.json` to `<lang>.json` (BCP-47: `pt-BR`, `zh-Hans`). Keep the
   `_meta` block and set `language`, `source: "en"` and your provenance.
2. Translate every value. Watch plurals: Hungarian and English use
   `one`/`other`; Japanese and Chinese use only `other`; French treats 0
   as `one`; German groups thousands with `.`, Hungarian with a space and
   uses a decimal comma.
3. Run the checks:
   ```bash
   uv run --no-sync erp i18n check   # completeness, metadata labels, pseudo freshness, lint
   uv run --no-sync erp i18n stats    # per-language coverage
   ```
4. Run the test suites on both sides — they share one vectors file, so a
   drift fails loudly:
   ```bash
   uv run --all-packages --all-groups pytest packages/erp-core/tests/test_i18n_vectors.py -q
   pnpm --filter @justerp/engine exec vitest run tests/i18n-vectors.test.ts
   ```
5. Open a pull request with the catalog. A maintainer adds the one
   registry entry and the language ships.

## Test-only locales

`en-XA` (accented, expanded) and `ar-XB` (pseudo right-to-left) are
generated from English — never hand-edit them:

```bash
uv run --no-sync erp i18n pseudo --write
```

Switch the profile to one of them to find untranslated or overflowing
chrome before it ships. Hungarian is also exercised by a hermetic
end-to-end spec that checks menu, form, statement, payment and Tax
Settings labels plus HUF/EUR/JPY formatting.

## Country packs and formats

A country pack declares the regional defaults (language, locale,
currency and display places, date/number overrides, first weekday,
address/phone/tax-id rules, fiscal-year start and the suggested tax
provider). The kernel reads them through the opt-in
`country.pack.<code>` service seam; the tenant selects one with the
Company **Country** field. See [Writing a country pack](authoring/country-packs.md).

## Translation policy

How translations are produced and reviewed (machine-assisted first draft
reviewed by a native speaker, community pull requests, a translation
platform later) is decided by the maintainer. What never changes: English
stays the source, catalogs record their provenance, and nothing needs an
external translation service at runtime — catalogs are static assets.
