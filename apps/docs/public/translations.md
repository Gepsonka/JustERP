---
title: Translating JustERP
sidebar_position: 6
---

JustERP ships in English, Spanish, French, German, Portuguese (Brazil),
Chinese (Simplified) and Japanese, with more languages arriving as
community catalogs. Translating is files plus one registry entry — never
a code change.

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

## Add or improve a language

1. Copy `en.json` to `<lang>.json` (BCP-47: `pt-BR`, `zh-Hans`). Keep the
   `_meta` block and set `language`, `source: "en"` and your provenance.
2. Translate every value. Watch plurals: Japanese and Chinese use only
   `other`; French treats 0 as `one`; German groups thousands with `.`.
3. Run the checks:
   ```bash
   uv run --no-sync erp i18n check   # completeness, pseudo freshness, lint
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
chrome before it ships.

## Translation policy

How translations are produced and reviewed (machine-assisted first draft
reviewed by a native speaker, community pull requests, a translation
platform later) is decided by the maintainer. What never changes: English
stays the source, catalogs record their provenance, and nothing needs an
external translation service at runtime — catalogs are static assets.
