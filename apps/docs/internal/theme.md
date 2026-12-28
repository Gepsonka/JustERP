---
title: "Tenant themes"
sidebar_position: 5
---

# Tenant themes

Per-tenant design-token overrides on top of the built-in `justerp` base
theme (`packages/ui/themes/justerp.theme.json`). After a change there, run
`pnpm --filter @justerp/ui build:theme`: it also writes the copy in `erp-core`,
which the server uses. The web editor
(`apps/web/src/theme/ThemeEditorPage.tsx`) validates with the TypeScript
engine (`resolveTheme` + `checkContrast`); the API re-validates with a
pure-Python port
(`packages/erp-core/src/erp_core/metadata/theme.py`) so a crafted request
cannot save what the editor rejects. One shared vector file,
`packages/ui/themes/vectors.json`, pins both engines to identical
accept/reject behavior and both test suites run it — a drift between the
two fails a test.

## Storage

- A theme is a `meta.customization` row with `kind = 'theme'` and
  `target = 'theme'`, one row per tenant at most (partial unique index
  `uq_customization_theme_per_tenant`). The payload is the token override
  JSON (`extends: "justerp"` plus only the changed tokens).
- A company layer is a second row with
  `target = 'theme/company/<company uuid>'`, one per company at most
  (partial unique index `uq_customization_theme_company`). The API merges the company layer over the tenant layer
  (`merge_theme_overrides`: per-token, per-mode for colors and shadows;
  identity falls back to the tenant brand) and validates the merged
  result, so contrast runs on what the company's users actually see. A
  `PUT` with no token changes deletes the row instead of storing an
  empty layer.
- Every query binds the caller's `tenant_id`, so one tenant's
  theme is invisible to every other tenant. Company reads and writes
  additionally check the company row (`core.company`, live i.e.
  `deleted_at is null`) in the caller's tenant — another tenant's
  company id answers the same `404` as an unknown one. Theme targets
  never match an entity prefix, so theme rows never pollute entity
  fingerprints or ETags — and `find_orphan_reason` returns `None` for
  `kind = 'theme'` before the entity check, so the rows are never
  flagged orphaned.
- Writes are audited like every customization (the kernel audit hook).
  Theme changes do not move entity metadata ETags.
- Config-as-code exports theme rows as `target#kind` customizations
  (`packages/erp-core/src/erp_core/config_kinds/kinds.py`); on apply, a
  company layer whose company is gone in the target tenant is skipped
  with an orphan reason instead of leaving a row no endpoint serves.

## Validation

`validate_theme_override` runs the full pipeline and raises
`ValidationError` with **every** issue at once (`field_errors`), never
just the first:

1. The `extends` base must be known (today only `justerp`).
2. Only known tokens in known groups (`colors`, `radius`, `borderWidth`,
   `shadow`, `spacing`, `opacity`, `fonts`).
3. Grammar per token: hex colors (`#rgb`/`#rrggbb`) or `{alias}`
   references; numeric lengths with whitelisted units; strict box-shadow
   lists; plain font stacks. Aliases resolve per mode with cycle and
   depth detection; a bad value cascades to its alias users (each is
   reported: `colors.chart-1.*`, `colors.ring.*`).
4. Every base contrast rule must pass in the overridden modes; failures
   report `mode`, `text`, `on`, measured `ratio`, and `min`.

Anything outside the token grammar — `url(`, `expression(`, `;`, `{`,
`}`, comments, `@import`, backslashes, control characters — is rejected
in token values, token names, and every free-text field that reaches CSS.
The served CSS is built from the validated token table only, never by
concatenating untrusted strings.

## API

All routes live in `apps/api/src/erp_api/theme.py` and are registered
before the generic `meta` router so the exact path wins. Reads need any
signed-in tenant member; writes need the Tenant Admin role.

| Method   | Path                                               | Notes                                                |
| -------- | -------------------------------------------------- | ---------------------------------------------------- |
| `GET`    | `/api/v1/meta/theme`                               | Compiled CSS plus override JSON; `ETag`, `304`       |
| `PUT`    | `/api/v1/meta/theme`                               | Validate (all issues at once) and upsert; `ETag`     |
| `DELETE` | `/api/v1/meta/theme`                               | Reset to the built-in default (idempotent `204`)     |
| `GET`    | `/api/v1/meta/theme/companies/{company_id}`        | Effective theme: company layer over tenant           |
| `PUT`    | `/api/v1/meta/theme/companies/{company_id}`        | Validate merged, upsert layer (empty clears); `ETag` |
| `DELETE` | `/api/v1/meta/theme/companies/{company_id}`        | Drop the layer; inherit tenant (`204`; `404` empty)  |
| `GET`    | `/api/v1/meta/theme/mode`                          | Caller's `light` / `dark` / `system` (default)       |
| `PUT`    | `/api/v1/meta/theme/mode`                          | Persist the caller's mode; caller-only               |
| `GET`    | `/api/v1/meta/branding`                            | Logo/favicon metadata (`null` where empty)           |
| `PUT`    | `/api/v1/meta/branding/{kind}`                     | Upload one file (raster only, capped); `ETag`        |
| `DELETE` | `/api/v1/meta/branding/{kind}`                     | Remove one file (`204`; `404` empty)                 |
| `GET`    | `/api/v1/meta/branding/{kind}/content`             | Serve bytes (ETag, 304, hardened headers)            |
| `GET`    | `/api/v1/meta/branding/companies/{id}`             | Company files over the tenant files                  |
| `PUT`    | `/api/v1/meta/branding/companies/{id}/{k}`         | Company file (overrides tenant)                      |
| `DELETE` | `/api/v1/meta/branding/companies/{id}/{k}`         | Drop the layer; tenant file applies                  |
| `GET`    | `/api/v1/meta/branding/companies/{id}/{k}/content` | Effective bytes + `X-Brand-Scope`                    |

`GET` response shape:

```json
{
  "id": "custom",
  "name": "Custom theme",
  "override": { "extends": "justerp", "colors": {} },
  "css": ":root[data-brand=\"custom\"]{...}",
  "etag": "\"abc123\""
}
```

With no override stored, the API serves the built-in theme
(`id: "justerp"`, `override: null`). Company responses add
`company_id` (the resolved company) and `company_layer` (the stored
layer, `null` when the company inherits the tenant theme); tenant
responses leave both `null`. The mode preference lives in the
caller's `core.user_view_settings` row (`entity_key: 'theme'`,
`view_type: 'mode'`) and never invalidates metadata caches. A 400
carries every issue together:

```json
{ "errors": [{ "field": "extends", "message": "..." }] }
```

## Frontend

- `packages/engine-web/src/api-client.ts`: `getTheme` (ETag +
  `If-None-Match`, `304` reuses the cache), `putTheme`, `deleteTheme`,
  `getCompanyTheme` / `putCompanyTheme` / `deleteCompanyTheme` (company
  layer over the same ETag protocol, one shared fetcher), `getThemeMode`,
  `putThemeMode`, `getBranding` / `putBrandAsset` / `deleteBrandAsset`
  and the company variants, plus `fetchBrandAssetBytes`
  (bearer-authenticated bytes for blob URLs). Theme and branding reads
  take the same explicit `silentUnauthorized` option (`RequestOptions`):
  a 401 then rejects without the global sign-out redirect, so the shell
  degrades instead of bouncing to `/login`; loud by default everywhere,
  so a truly dead token still signs out through the session-owning
  queries.
- `apps/web/src/theme/tenantTheme.ts`: `useTenantTheme(companyId?)`
  paints the cached copy synchronously (no flash of the default theme)
  and reconciles with the server; the cache key and the pre-paint
  script are company-scoped (`justerp-tenant-theme:{tenant}:{company}`)
  so tenant and company themes never share a cache entry. `AppShell`
  passes the caller's default company from the switcher's shared
  `["session", "tenants"]` memberships (the `default_company_id` rides
  on `GET /api/v1/session/tenants`, so company resolution adds no boot
  request), so every user lands on their company's layer. An unknown
  company (`undefined`, memberships still loading) skips the effect
  instead of flashing the tenant theme first; a stale or deleted
  company answers 404 and falls back to the tenant theme, never the
  built-in one. Exactly one `<style id="justerp-tenant-theme">` holds the
  CSS and `data-brand` on `<html>` scopes it; switching tenants or
  companies repaints from that scope's cache.
- `data-theme` on `<html>` carries the mode preference (`light`, `dark`;
  absent means follow the OS). The header switcher persists through
  `PUT /api/v1/meta/theme/mode` and falls back to `localStorage` when
  the server is unreachable.
- The editor route is `/app/admin/theme`, linked from the user menu for
  Tenant Admins. The **Scope** picker (shown when the tenant has
  companies) switches between the tenant override and one company
  layer; drafts are always the layer being edited, while the live
  preview merges them over the tenant theme
  (`mergeThemeLayers` in `@justerp/ui`, the TypeScript mirror of the
  server merge, pinned by the same vectors). Its preview
  `<style id="justerp-theme-preview">` carries the draft only; saving
  applies the server CSS to the tenant style tag and reseeds the
  scope's cache.
- Shipped examples live in `packages/ui/themes/examples/` with committed
  CSS verified byte-for-byte by `theme-examples.test.ts`: `harbor` (the
  `data-brand` path) and `high-contrast` (every text pair at 7:1 or
  better, pinned by `theme-high-contrast.test.ts` and resolved by the
  Python engine in `test_theme_examples.py`).

## Print formats

Print templates render with a `theme` variable (issue #109, §17.7):
`load_theme_for_print` merges the snapshot company's layer over the
tenant theme and returns the light-mode letterhead tokens plus the
brand identity (`id`, `name`, `company_id`, `colors` with `primary`,
`primary-foreground`, `highlight`, `highlight-foreground`, and the
logo as a `theme.logo` data URI). Letterhead colors should come from
`theme.colors` so print and screen stay consistent. A corrupt stored
layer degrades to the tenant (then built-in) theme instead of failing
the render; batch renders memoize the theme per company so
mixed-company batches load each scope once.

## Brand assets

Logo and favicon uploads live in `core.tenant_asset`, one row per
(tenant, kind) plus one per (tenant, company, kind), served by `apps/api/src/erp_api/branding.py`:
`GET /api/v1/meta/branding` describes the files, `PUT/DELETE /{kind}`
manage them (Tenant Admin only), `/{kind}/content` serves the bytes,
and `/companies/{id}` (+ `/{kind}`, `/{kind}/content`) mirror the
company theme layering with tenant fallback.

Why a bytea table instead of the document attachment flow (§20):
brand assets belong to the tenant or company, not to a document —
there is no parent record to claim an attachment against, and the
shell, print letterheads and notification emails all read the tenant
or company scope directly. The trade-off is bounded deliberately:
raster images only (PNG, JPEG, WebP, ICO; SVG is refused), 256 KiB
per logo and 64 KiB per favicon, decoded-pixel caps, and the audit
trail records metadata only (media type, size, sha256) — never the
bytes (the kernel audit hook redacts the `data` key of `core.tenant_asset`).
Content responses carry `nosniff`, a sandboxed CSP, an explicit inline
disposition, a real ETag with 304 handling, `private, no-cache`, and
`X-Brand-Scope` naming which scope served the bytes (company URLs
fall back to the tenant file explicitly).

`<img>` and `<link rel="icon">` cannot send an Authorization
header, and the content endpoints are bearer-only, so elements never
point at `/api/...` URLs: the web client fetches the bytes with the
token (`fetchBrandAssetBytes`) and shows blob URLs (one per scope,
kind and file version; superseded versions revoked). No public
unauthenticated brand route exists.

## Notifications

Notification templates render with the same tenant `theme` variable
(print colors plus the brand identity); an explicit `theme` key in the
notify `context` wins, otherwise the tenant theme fills it in. A
corrupt stored theme degrades to the built-in tokens with a warning
instead of failing the send; infrastructure errors propagate.

## What is intentionally missing

Per-company notification branding (the notify call has no company
context today; emails use the tenant theme) and a company switcher in
the shell (the company layer follows the user's default company) are
out of scope and tracked separately.
