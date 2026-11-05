---
title: "Tenant themes"
sidebar_position: 5
---

# Tenant themes

Per-tenant design-token overrides on top of the built-in `justerp` base
theme (`packages/ui/themes/justerp.theme.json`). The web editor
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
  (partial unique index `uq_customization_theme_company`, migration
  `0059`). The API merges the company layer over the tenant layer
  (`merge_theme_overrides`: per-token, per-mode for colors and shadows;
  identity falls back to the tenant brand) and validates the merged
  result, so contrast runs on what the company's users actually see. A
  `PUT` with no token changes deletes the row instead of storing an
  empty layer.
- Rows are tenant-scoped by forced row-level security, so one tenant's
  theme is invisible to every other tenant. Company reads and writes
  additionally check the company row (`core.company`, live i.e.
  `deleted_at is null`) in the caller's tenant — another tenant's
  company id answers the same `404` as an unknown one. Theme targets
  never match an entity prefix, so theme rows never pollute entity
  fingerprints or ETags — and `find_orphan_reason` returns `None` for
  `kind = 'theme'` before the entity check, so the rows are never
  flagged orphaned.
- Writes are audited through the standard customization audit trigger.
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

| Method   | Path                                        | Notes                                                |
| -------- | ------------------------------------------- | ---------------------------------------------------- |
| `GET`    | `/api/v1/meta/theme`                        | Compiled CSS plus override JSON; `ETag`, `304`       |
| `PUT`    | `/api/v1/meta/theme`                        | Validate (all issues at once) and upsert; `ETag`     |
| `DELETE` | `/api/v1/meta/theme`                        | Reset to the built-in default (`204`; `404` empty)   |
| `GET`    | `/api/v1/meta/theme/companies/{company_id}` | Effective theme: company layer over tenant           |
| `PUT`    | `/api/v1/meta/theme/companies/{company_id}` | Validate merged, upsert layer (empty clears); `ETag` |
| `DELETE` | `/api/v1/meta/theme/companies/{company_id}` | Drop the layer; inherit tenant (`204`; `404` empty)  |
| `GET`    | `/api/v1/meta/theme/mode`                   | Caller's `light` / `dark` / `system` (default)       |
| `PUT`    | `/api/v1/meta/theme/mode`                   | Persist the caller's mode; caller-only               |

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
  layer over the same ETag protocol), `getThemeMode`, `putThemeMode`.
- `apps/web/src/theme/tenantTheme.ts`: `useTenantTheme(companyId?)`
  paints the cached copy synchronously (no flash of the default theme)
  and reconciles with the server; the cache key and the pre-paint
  script are company-scoped (`justerp-tenant-theme:{tenant}:{company}`)
  so tenant and company themes never share a cache entry. `AppShell`
  passes the caller's default company from the switcher's shared
  `["session", "tenants"]` memberships (the `default_company_id` rides
  on `GET /api/v1/session/tenants`, so company resolution adds no boot
  request), so every user lands on their company's layer. Exactly one `<style id="justerp-tenant-theme">` holds the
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
  (`mergeThemeLayers` in `themeDraft.ts`, the TypeScript mirror of the
  server merge, unit-tested to the same semantics). Its preview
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
`primary-foreground`, `highlight`, `highlight-foreground`). Letterhead
colors should come from `theme.colors` so print and screen stay
consistent. A corrupt stored layer degrades to the tenant (then
built-in) theme instead of failing the render; batch renders load the
theme per body so mixed-company batches keep each document's letterhead.

## What is intentionally missing

Logo and favicon upload (needs attachments), and theme tokens in
notification emails, are out of scope and tracked separately.
