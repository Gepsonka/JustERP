---
title: Tenant language settings
sidebar_position: 11
---

Tenant admins control which languages their tenant speaks: the default
language, an optional restriction of the allowed languages, per-language
labels, and overrides for any string. Everything is tenant-scoped —
another tenant never sees or inherits your settings.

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

- `default_language` — a supported language code (`en`, `de`, `pt-BR`,
  `zh-Hans`, …), or `null` for no opinion. An explicit `"en"` beats a
  German browser; `null` follows it.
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

## Custom fields

Tenant custom fields carry one label today; per-language labels ride the
same string-override mechanism (`<entity>.fields.<name>.label`), and the
field manager UI gains per-language editing as the admin screens are
converted to the catalog (tracked per slice, not in this release).
