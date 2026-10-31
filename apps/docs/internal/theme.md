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
- Rows are tenant-scoped by forced row-level security, so one tenant's
  theme is invisible to every other tenant. `target = 'theme'` never
  matches an entity prefix, so theme rows never pollute entity
  fingerprints or ETags — and `find_orphan_reason` returns `None` for
  `kind = 'theme'` before the entity check, so the row is never flagged
  orphaned.
- Writes are audited through the standard customization audit trigger.
  Theme changes do not move entity metadata ETags.
- Only the tenant level is served: the app has no notion of an active
  company (there is a `core.Company` entity but no company context in the
  web client), so per-company themes are recorded as future work.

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

| Method   | Path                        | Notes                                              |
| -------- | --------------------------- | -------------------------------------------------- |
| `GET`    | `/api/v1/meta/theme`        | Compiled CSS plus override JSON; `ETag`, `304`     |
| `PUT`    | `/api/v1/meta/theme`        | Validate (all issues at once) and upsert; `ETag`   |
| `DELETE` | `/api/v1/meta/theme`        | Reset to the built-in default (`204`; `404` empty) |
| `GET`    | `/api/v1/meta/theme/mode`   | Caller's `light` / `dark` / `system` (default)     |
| `PUT`    | `/api/v1/meta/theme/mode`   | Persist the caller's mode; caller-only             |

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
(`id: "justerp"`, `override: null`). The mode preference lives in the
caller's `core.user_view_settings` row (`entity_key: 'theme'`,
`view_type: 'mode'`) and never invalidates metadata caches. A 400
carries every issue together:

```json
{ "errors": [{ "field": "extends", "message": "..." }] }
```

## Frontend

- `packages/engine-web/src/api-client.ts`: `getTheme` (ETag +
  `If-None-Match`, `304` reuses the cache), `putTheme`, `deleteTheme`,
  `getThemeMode`, `putThemeMode`.
- `apps/web/src/theme/tenantTheme.ts`: `useTenantTheme` paints the cached
  copy synchronously (no flash of the default theme) and reconciles with
  the server; exactly one `<style id="justerp-tenant-theme">` holds the
  CSS and `data-brand` on `<html>` scopes it. A tiny dependency-free
  inline script in `apps/web/index.html` replays the cache before React
  boots. Switching tenants repaints from that tenant's cache.
- `data-theme` on `<html>` carries the mode preference (`light`, `dark`;
  absent means follow the OS). The header switcher persists through
  `PUT /api/v1/meta/theme/mode` and falls back to `localStorage` when
  the server is unreachable.
- The editor route is `/app/admin/theme`, linked from the user menu for
  Tenant Admins. Its preview `<style id="justerp-theme-preview">` carries
  the draft only; saving applies the server CSS to the tenant style tag
  and reseeds the cache.

## What is intentionally missing

Logo and favicon upload (needs attachments), theme tokens in print
formats and emails, config-as-code export of themes, and the optional
high-contrast built-in are out of scope and tracked separately.
