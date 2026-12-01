---
title: Customization API (form layout and field overrides)
sidebar_position: 9
---

# Customization API (form layout and field overrides)

The Customize dialog's **Layout** and **Overrides** tabs (issue #41) are
served by the tenant-admin endpoints in
`apps/api/src/erp_api/customization.py`, next to the custom-field routes
documented in [Custom fields](../custom-fields.md). Reads need the
entity's read grant; every write needs the Tenant Admin role (anything
else gets a 403). All rows are tenant-scoped by forced row-level security,
validated against the compiled metadata (unknown views, fields, and
operations are rejected with 400), audited through the `meta.customization`
trigger, and invalidate the compiled-metadata cache (the ETag moves, so
the web app picks changes up once its metadata queries refetch).

Custom fields stay on their original routes; everything here covers the
`view_patch` and `property_override` kinds.

## Routes

| Method   | Path                                                      | Notes                                              |
| -------- | --------------------------------------------------------- | -------------------------------------------------- |
| `GET`    | `/api/v1/meta/{entity}/customizations`                    | The tenant's customizations for the entity         |
| `POST`   | `/api/v1/meta/{entity}/view-patches`                      | Create one patch for a view (`view`, `operations`) |
| `PATCH`  | `/api/v1/meta/{entity}/view-patches/{view}`               | Replace the patch for a view                       |
| `DELETE` | `/api/v1/meta/{entity}/view-patches/{view}`               | Reset a view to default                            |
| `POST`   | `/api/v1/meta/{entity}/property-overrides`                | Create (`field`, `property`, `value`)              |
| `PATCH`  | `/api/v1/meta/{entity}/property-overrides/{field}/{prop}` | Change an override's value                         |
| `DELETE` | `/api/v1/meta/{entity}/property-overrides/{field}/{prop}` | Remove an override                                 |
| `POST`   | `/api/v1/meta/{entity}/customizations/preview`            | Preview without saving                             |
| `GET`    | `/api/v1/meta/{entity}/orphans`                           | Orphaned customizations report                     |
| `DELETE` | `/api/v1/meta/{entity}/customizations/{id}`               | Discard one customization                          |
| `POST`   | `/api/v1/meta/{entity}/customizations/{id}/repoint`       | Re-point an orphan at a live target                |

One `view_patch` row exists per view: creating a patch for a view that
already has one is a 400 naming the existing row, and updating replaces
the operations wholesale.

`GET customizations` accepts an optional `?kind=` filter
(`view_patch` or `property_override`). Each item carries the payload plus
`orphan_reason` (null while the target is live).

## Payloads

A view patch is the op list from
`packages/erp-core/src/erp_core/metadata/patches.py` — the same ops the
patch engine applies at compile time, so no parallel mechanism exists:

```json
{
  "view": "form",
  "operations": [
    { "op": "move", "ref": "f_email", "target": "f_name", "position": "before" },
    { "op": "hide", "ref": "f_phone" },
    { "op": "set_props", "ref": "f_email", "props": { "label": "Work email" } }
  ]
}
```

A property override is one row per `(field, property)`:

```json
{ "field": "email", "property": "required", "value": true }
```

Overridable properties are `label`, `required`, `read_only`,
`in_list_view`, `in_filter`, and `default`. The layer rules
(`ARCHITECTURE.md` §8) apply: `required` and `read_only` tighten only (a
tenant cannot loosen a module constraint), everything else is free. The API
rejects anything that would break the entity — unknown fields, type
changes on standard fields, overrides on custom fields — with a 400 in the
usual `errors[]` shape.

## Preview and orphans

`POST customizations/preview` takes the same body as a create (`kind` plus
`view`/`operations` or `field`/`property`/`value`) and returns the compiled
view or field the write would produce. Nothing is persisted: the preview
row is compiled with `skip_customization_ids` semantics and discarded.

`GET orphans` lists the tenant's customizations whose target a module
upgrade removed, each with a human-readable reason
(`find_orphan_reason`). `DELETE customizations/{id}` discards one;
`POST customizations/{id}/repoint` takes `{"target": "<live target>"}` and
moves an orphan onto a field or view that exists, after which it compiles
normally again.
