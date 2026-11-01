---
title: "Localization architecture"
---

Slice 1 of issue 254: the kernel language mechanism end to end, proven
on the shell, sign-in, profile and error boundaries plus one module
(CRM, in German and Japanese). The remaining kernel pages convert family
by family in later slices; per-module catalogs land per module.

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
  (display-only, tenant-admin writes, RLS-scoped, orphan-tracked).
- **Frontend**: `I18nProvider` (previous language paints until the next
  catalog lands), `LanguageSwitcher`, `dir`/`lang` on the document from
  day one, logical CSS properties in the shell chrome.
- **Server formatting**: `RenderContext` (language + time zone) over
  Babel/CLDR; CSV/XLSX exports stay locale-neutral with an explicit
  opt-in.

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

Remaining kernel pages (admin, views, activity), per-module catalogs
beyond CRM/de/ja, admin UI for label editing, Supabase Auth email
template translation (configuration only), documentation-site
translation, collation/sorting, country packs (stays in #64).
