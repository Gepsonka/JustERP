---
title: "Custom fields"
sidebar_position: 4
---

# Custom fields

Tenant Admins add per-tenant fields to any customizable entity from the
Customize dialog, with no deploy. The field flows everywhere at once: the
record form, the list columns (when _show in list_ is on), the filter bar,
and the API response. This page describes how they are stored, the API
behind the dialog, and the limits.

## Storage

- A custom field is a `meta.customization` row with `kind = 'custom_field'`
  and `target = '<module>.<Entity>'`. The row is tenant-scoped by forced
  row-level security, so one tenant's fields are invisible to every other
  tenant.
- Values live in the record's `custom` JSONB column, keyed by field name.
  Standard columns never change shape, and no DDL runs when a field is
  added.
- The compiler (`packages/erp-core/src/erp_core/metadata/compiler.py`)
  merges the tenant's custom fields into the compiled entity: each field
  becomes `storage: custom`, `module: tenant`, and joins the synthesized
  form layout, the list layout (when `in_list_view`), and the filter set
  (when `in_filter`). Stored form/list layouts gain the same nodes, so a
  customized layout never hides a tenant field.
- The compiled ETag moves on every customization write (the fingerprint
  covers the tenant's rows), so the web app picks the field up without a
  reload once its metadata queries are invalidated.
- Deactivating a field deletes the customization row: the field disappears
  from metadata, forms, lists, and filters, but stored values stay in the
  JSONB. Re-creating the same name re-activates the field and the old
  values reappear.

## API

All routes live in `apps/api/src/erp_api/customization.py`. Reads need the
entity's read grant; writes need the Tenant Admin role.

| Method   | Path                                         | Notes                                                |
| -------- | -------------------------------------------- | ---------------------------------------------------- |
| `GET`    | `/api/v1/meta/{entity}/custom-fields`        | The tenant's fields for the entity                   |
| `POST`   | `/api/v1/meta/{entity}/custom-fields`        | Create; `name` and `type` are immutable afterwards   |
| `PATCH`  | `/api/v1/meta/{entity}/custom-fields/{name}` | Label, options, required, list visibility, help text |
| `DELETE` | `/api/v1/meta/{entity}/custom-fields/{name}` | Deactivate (values are kept)                         |

Create payload:

```json
{
  "name": "loyalty_tier",
  "type": "select",
  "label": "Loyalty tier",
  "options": ["Bronze", "Silver", "Gold"],
  "required": false,
  "in_list_view": true,
  "help_text": "Shown under the field on the form."
}
```

Every write bumps the metadata version for the ETag, evicts the compiled
cache for the tenant and entity, and is audited like any other metadata
change.

## Validation and limits

- `name` matches `^[a-z][a-z0-9_]{1,40}$` and must not clash with a
  standard field, another custom field, or reserved names (`custom`,
  `id`, `version`, …). The dialog derives it from the label; the API
  enforces it.
- Supported types for this ticket: `data`, `text`, `int`, `decimal`,
  `check`, `date`, `select`. `select` needs a non-empty options list of
  unique strings (max 50).
- Child entities (`is_child`) and entities that disallow customization
  reject the write with 400.
- The resource API validates `custom` values against the compiled
  definitions on create and update (type coercion, required, select
  membership); unknown keys are rejected with a field error in the same
  `errors[]` shape as other validation failures. Never trust the client.
- Custom columns are not sortable in the list (no index backs ad-hoc
  JSONB keys) and partial expression indexes stay capped at five per
  tenant (`ARCHITECTURE.md` §6.5).
