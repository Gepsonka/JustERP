---
title: "Settings (singleton documents)"
---

# Settings (singleton documents) (`ARCHITECTURE.md` §20)

A singleton entity keeps exactly one document per tenant: the module's
settings. The document is created lazily from the field defaults on first
read, updated through a dedicated endpoint with optimistic locking, and
read from hooks as a frozen typed snapshot. `GET /api/v1/meta/{entity}`
exposes the `singleton` flag so the frontend can route singletons to
their form (frontend routing itself is a follow-up ticket).

## Declaring a singleton entity

```yaml
entity: Settings
module: billing
table: billing.settings
label: Billing settings
singleton: true
naming:
  series: BILLING-SETTINGS
fields:
  - name: mode
    type: text
    label: Mode
    default: auto
```

Rules, enforced by the metadata sync (loader) and again by the compiler:

- `singleton: true` is rejected on child entities (`is_child`).
- The naming series must be fixed literal text: no counter, no date part,
  no `{field}` reference. A `naming_override` customization on a singleton
  is rejected for the same reason: the document name never varies.
- An entity may omit `naming` entirely; the engine then names the document
  after the entity key.

## Storage: one row per tenant

Module migrations put the uniqueness in the database with the platform
helper (migration `0023`):

```sql
select core.create_entity_table('billing', 'settings', false);
alter table billing.settings add column mode text;
select core.make_singleton('billing', 'settings');
```

`core.make_singleton(schema, table)` adds a unique index on
`(tenant_id)` (idempotent), so at most one live document exists per
tenant. It revokes nothing and grants nothing: table creation (RLS,
`erp_engine` grants, audit trigger) stays in `create_entity_table`.

## Endpoints

| Method & path                     | Purpose                                       | Success | Notes                                                                            |
| --------------------------------- | --------------------------------------------- | ------- | -------------------------------------------------------------------------------- |
| `GET /api/v1/settings/{entity}`   | Read the tenant's document, creating it first | `200`   | `read` grant required; creation runs hooks, audit and outbox (`created` event)   |
| `PATCH /api/v1/settings/{entity}` | Update; body carries `version`                | `200`   | `write` grant required; stale `version` returns `409`; emits the `updated` event |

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
caller may read.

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
