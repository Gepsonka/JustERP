---
title: "Localization architecture"
---

Issue 254 built the kernel language mechanism end to end; issue 64 adds
Hungarian (beta, machine-assisted draft pending native review) for the
Phase 3 finance application, country pack hooks, module error codes and
the formatting audit. Issue 337 filled every remaining Hungarian key, so
the kernel and every module that ships a `hu.json` are complete; the few
values still equal to English are codes and examples, reported honestly by
`erp i18n stats`.

## The pieces

- **Registry** (`erp_core.i18n.registry`, mirrored in
  `@justerp/engine`): wave-1 languages plus `en-XA`/`ar-XB` pseudo
  locales, BCP-47 canonicalization, base-language fallback, and the
  resolution order (user, tenant default, `Accept-Language`, English).
  The tenant default is nullable: an empty default keeps
  `Accept-Language` live. Both mirrors resolve identically (parity
  tests), and the same `vectors.json` pins the two message
  implementations.
- **Catalogs**: ICU MessageFormat in JSON, one source of truth read by
  Vite (code-split, lazy per language) and as Python package data.
  English is the key authority; `_meta` records language, source,
  provenance and completeness.
- **Tooling**: `erp i18n extract | check | stats | pseudo`. `check`
  gates CI: code-used keys exist in English, every _complete_
  declared language matches English per key, pseudo-locales are fresh,
  kernel catalogs carry no module strings, and converted frontend files
  carry no hard-coded strings (allowlist
  `apps/web/src/i18n/unconverted.json` only shrinks). A catalog whose
  `_meta.completeness` is not `"complete"` may be missing keys while
  the English keys settle: those fall back per key to English at runtime
  and surface as `WARN … falls back to English for N keys (bulk
translation pass pending)`, never as `FAIL`. Wave-1 translations are
  filled by a bulk pass after the English keys settle; marking a catalog
  `"complete"` re-enables the strict per-key match.
- **Backend**: `Accept-Language` in, `Content-Language` out.
  Problem+json keeps `type` codes and field names, localizes `title`
  always and `detail`/per-field messages when the error carries a
  stable `code`. Metadata labels resolve at the edge (tenant overrides,
  then catalogs by metadata path, then source text) with a per-language
  ETag suffix; the compiled cache is never multiplied.
- **Tenant settings**: `core.tenant.default_language` (nullable) and
  `allowed_languages`, `GET/PATCH /api/v1/tenants/current` (admin),
  profile language validated against the allowed set, `GET
/api/v1/meta/languages` and the `GET /api/v1/meta/strings` merge the
  shell layers over static catalogs.
- **Tenant overrides**: the `string_override` customization kind
  (display-only, tenant-admin writes, tenant-scoped, orphan-tracked).
- **Frontend**: `I18nProvider` (previous language paints until the next
  catalog lands), `LanguageSwitcher`, `dir`/`lang` on the document from
  day one, logical CSS properties in the shell chrome.
- **Time zone**: `erp_core.time_zones` on the server and `moments.ts` in
  engine-web decide it, and nothing else does (issue #538). The API sets the
  person's zone when it opens their transaction, `engine_transaction_for_job`
  sets it in the worker, and code below asks `today()` or `local_now()`. Never
  use `date.today()`, `new Date().toLocaleString()` or the UTC day for something
  that a person reads. A job that a person asked for takes the zone along in its
  payload, because the browser's is not stored.
- **Late catalogs**: the files of one language load at the same time, and
  one that fails is skipped. Each module's texts go on screen as soon as
  its own files are in, so nothing outside a module waits for it. Until
  then `ModuleTexts` holds back the module's routes and slot
  contributions, and `t()` answers an empty string, not the key. The wait
  ends after `TEXTS_WAIT_LIMIT_MS` (5 s): a module with no file by then
  counts as failed and `t()` answers the key until its texts come, as a
  control with an empty name can't be used. A catalog registered after the
  start (a runtime module) is loaded when it registers. The kernel's English
  is bundled, so its texts in another language go on screen without waiting
  for the English file; a file that comes after the limit is shown too.
- **Server formatting**: `RenderContext` (language + time zone) over
  Babel/CLDR; CSV/XLSX exports stay locale-neutral with an explicit
  opt-in. Money shows CLDR display digits only for whole amounts and the
  full storage scale for fractions (`302 Ft`, `301,50 Ft`). The
  `i18n/currency_places.json` table is the source for those display and
  storage scales; engine-web ships a package-local copy with a parity test
  that fails if the two files diverge.
  Print templates
  receive the document -> company -> tenant language, call the kernel
  formatters, and keep the historical ISO/English output when no
  non-English language is resolved.
- **Catalog validation**: `erp i18n check` parses every message with the
  shared ICU parser, compares placeholders with English, validates plural
  categories per language, rejects empty/HTML values, and warns when a
  complete catalog still has many English-identical values.
- **Module errors**: a `DomainError.code` may be a module-namespaced
  catalog key (`tax_hu.error.unknown_category`); the API resolves it
  through the module catalog per request language and falls back to the
  English source text.
- **Country packs** (`erp_core.countries`): a runtime-checkable protocol
  registered as `country.pack.<code>` plus the matching tenant feature.
  The kernel Company country selects one; defaults fill only omitted
  fields. Tax Settings stores an empty provider until a person chooses,
  so the pack suggestion survives a settings read; an explicit `simple`
  wins. `GET /api/v1/countries` lists them; no kernel code names a pack.
- **Navigation sections**: each module contributes
  `<module>.nav.section.<slug>`; modules without catalogs fall back to the
  shared kernel section keys. Shared sections such as Accounting resolve
  to one label, never an English/Hungarian pair. `erp i18n check` requires
  the key in every language the module declares, including the title used
  by automatic entity rows; modules without a catalog and kernel menu
  entries use shared kernel keys. Navigation's automatic entity rows go
  through the same label and section helpers as manifest entries.

## Library choices

- Web messages: `intl-messageformat` (BSD-3-Clause), the reference ICU
  implementation — exact subset semantics guaranteed.
- Server messages: a small hand-rolled ICU subset twin (no new runtime
  dependency surface for parsing) over **Babel** (BSD-3-Clause, pure
  Python, CLDR data, no system libraries) for plurals and locale
  formats.
- No external translation service at runtime: catalogs are static
  assets, overrides live in the database (self-hosted and hosted alike,
  §9.15). Permissive licenses only; `license-check` stays green.

## Known divergences (pinned, not hidden)

- Date/time spellings drift between CLDR revisions (German medium in
  CLDR 42, Japanese short in 44). Shared vectors pin only historically
  stable styles; per-side tests cover the rest, and the TS wrapper pins
  bare `{d, date}`/`{t, time}` to `medium`/`short` so both sides agree.
- Unicode spaces in currency patterns normalize to plain spaces in both
  vector runners.

## Not in slice 1

Remaining kernel pages (admin, views, activity), more languages for the
finance modules, admin UI for label editing, translation of the auth
sidecar's emails (invitation, verification, recovery), documentation-site translation and
collation/sorting. Country packs are now implemented; the Hungarian
charts/NAV/EKÁER stay separate tickets.
