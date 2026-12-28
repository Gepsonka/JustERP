---
title: "Settings (singleton documents)"
---

# Settings (singleton documents) (`ARCHITECTURE.md` §20)

A singleton entity keeps exactly one document per tenant: the module's
settings. The document is created lazily from the field defaults on first
read, updated through a dedicated endpoint with optimistic locking, and
read from hooks as a frozen typed snapshot. `GET /api/v1/meta/{entity}`
exposes the `singleton` flag, and the web shell routes singletons to
their form at `/app/settings/{entity}` (see Settings pages below).

## Declaring a singleton entity

```python
# modules/billing/src/erp_billing/definitions/settings.py
from erp_core.definitions import Entity, Naming, Text


class Settings(Entity):
    label = "Billing settings"
    table = "billing.settings"
    singleton = True
    naming = Naming(series="BILLING-SETTINGS")

    mode = Text(default="auto")
```

Rules, enforced by the metadata sync (loader) and again by the compiler:

- `singleton = True` is rejected on child entities (`is_child`).
- The naming series must be fixed literal text: no counter, no date part,
  no `{field}` reference. A `naming_override` customization on a singleton
  is rejected for the same reason: the document name never varies.
- An entity may omit `naming` entirely; the engine then names the document
  after the entity key.

## Storage: one row per tenant

`singleton = True` in the entity's class is all a module author writes: the
generated migration (`erp db revision`,
[ADR 0013](../adr/0013-generated-module-schemas.md)) holds a unique index on
`(tenant_id)`, `ux_<table>_singleton_tenant`, so at most one live document
exists per tenant.

The kernel's own singleton, Tax Settings, gets it the same way. The unique index
is also the one that finds the tenant's row, so a singleton table has no other
index on `tenant_id` alone.

## Endpoints

| Method & path                     | Purpose                                       | Success | Notes                                                                                                         |
| --------------------------------- | --------------------------------------------- | ------- | ------------------------------------------------------------------------------------------------------------- |
| `GET /api/v1/settings/{entity}`   | Read the tenant's document, creating it first | `200`   | `read` grant required; creation runs hooks, audit and outbox (`created` event)                                |
| `PATCH /api/v1/settings/{entity}` | Update; body carries `version`                | `200`   | `write` grant required; stale `version` returns `409`; emits the `updated` event; `Idempotency-Key` supported |

Everything the resource API enforces applies: permissions and permlevels,
record rules, validation against the compiled fields (custom fields
included), hooks, naming, audit, outbox events, rate limiting and tenant
isolation. First reads are idempotent under concurrent requests
(`INSERT ... ON CONFLICT DO NOTHING`, then read the winner's row).

The generic resource routes refuse singletons with a clear `400`
(`list`, `create`, `bulk`, `search`, `delete`): singletons live at
`/api/v1/settings/{entity}`. Unknown entities return `404`; non-singleton
entities return `400`. The timeline and comments routes keep working on the
singleton's document id. The per-tenant OpenAPI document
(`GET /api/v1/openapi.json`) lists the settings paths for entities the
caller may read. The navigation menu (`GET /api/v1/meta/navigation`)
links singletons to their settings form: the entry carries
`"singleton": true` and `path: "/app/settings/{entity}"`.

## Settings pages

Module authors declare nothing extra: every readable singleton gets a
navigation entry automatically (a `module.yaml` entry pointing at the
entity is honoured too and resolves to the same path), and the web
shell renders the rest:

- The sidebar shows a Settings area below Apps, grouping the singleton
  entries of the tenant's enabled modules by app — collapsible, with
  the same keyboard support as the app groups. Singleton entries never
  appear under the regular navigation, and the command palette links
  them directly without offering a New item.
- `/app/settings/{entity}` renders the entity's compiled form directly:
  the heading is the entity label, there is no list, no New, and no
  delete. `/app/{entity}` and `/app/{entity}/new` of a singleton
  redirect there, so old bookmarks keep working.
- The form loads through `GET /api/v1/settings/{entity}` (created
  lazily on first read) and saves through `PATCH` with the document
  version; a concurrent change shows the same conflict banner as the
  record form. Custom fields, field permissions (`permlevel`),
  `depends_on`, and read-only handling are the record form's,
  unchanged. The Activity panel stays available on the singleton's
  document id, fed by the same timeline and comments routes.

## Typed access from hooks: `ctx.settings`

```python
async def before_insert(doc: dict, ctx: HookContext) -> None:
    settings = await ctx.settings("billing.Settings")
    if settings.mode == "closed":
        raise ValidationError("billing is closed")
```

- Returns a frozen Pydantic snapshot derived from the compiled fields
  (the same source as the write model): attribute access is typed and
  assignment raises.
- Unknown or non-singleton entity keys raise a clear error at the call.
- Reading settings never writes: a tenant without a document gets the
  compiled defaults, without creating a row.
- Snapshots are cached per request/transaction, so a hook reading twice
  costs one query; every request re-reads, so a `PATCH` is visible to the
  next hook call.

## Limits

- One singleton document per tenant; singletons cannot be submitted,
  cancelled, or bulk edited.
- No child tables on the settings row: `table` fields are excluded from
  the snapshot (they live in their own tables).
- `read_only` and computed fields are excluded from the snapshot.
- Module migrations remain forward-only: never edit `0023` or the pgTAP
  test `018`; add a new numbered migration instead.
