---
title: "Metadata compiler"
---

# Metadata compiler

One compiled JSON document per tenant and entity is what the web frontend
renders, what the API validates writes against, and what the SQL layer
maps to columns. This page describes the layers that build it, the
artifacts derived from it, the cache in front of it, and how to debug a
stale cache. Normative contract: `ARCHITECTURE.md` §7.5 and §8; code:
`packages/erp-core/src/erp_core/metadata/compiler.py`.

## Layers

Later layers win; every layer is validated, never silently ignored:

1. **Base** — `meta.field` rows with the link `target` restored from the
   entity `definition` JSON (the raw YAML, §7.3). Missing form/list views
   are synthesized from the field list; stored `meta.view` layouts win.
2. **Module patches** — `meta.patch` rows applied in module dependency
   order, restricted to the tenant's enabled modules (explicit
   `meta.tenant_module` `enabled` rows win; without any, every installed
   module applies — the same rule as navigation). `entity_patch` rows
   retarget fields (tightening-only: `required`/`read_only` can only turn
   on, choices can only narrow, no type or target changes);
   `view_patch` rows retarget view layouts. The compiler validates the
   order instead of re-sorting: a patch sequence that violates the
   dependency order is a layer error, because silently applying a later
   module's tightening under an earlier one would corrupt the result.
3. **Tenant customizations** — `meta.customization` rows in creation
   order: `custom_field` rows first (they add `storage: custom` fields
   that also join stored layouts), then `property_override` rows
   (tightening-only, applied through the same patch engine; a field
   property or the entity label), then `view_patch` rows (layout
   operations, which therefore see every field above). A bad row raises
   `MetadataCompileError` naming the entity and the layer.

The process-global module order comes from the module loader
(`set_module_order`); without one, patch modules sort alphabetically,
which coincides with the resolver tie-break.

Permissions are **not** part of the document: the effective grants stay
resolved per request by `PermissionStore.for_entity` (module rows plus
the tenant's `permission_rule`/`record_rule` customizations,
tighten-only). There is no workflow metadata table today — the document
carries `is_submittable` plus the `workflow_state` field.

## Derived artifacts

All three read the compiled document and nothing else, so they cannot
disagree about where a field lives:

- the Pydantic write model (`apps/api/src/erp_api/models.py`),
- the SQL column map (`sql_column_map`: real `column`s, `custom` JSONB
  fields, and `children` table targets),
- the Zod-ready schema description the frontend builds its forms from
  (`packages/engine-web/src/schema.ts`: every field carries name, type,
  label, required, read-only, options, link target, and default).

## Cache and invalidation

An in-process LRU (512 entries) keyed by
`(tenant_id, entity_key, metadata_version, customization_fingerprint)`.
The fingerprint covers the tenant's own customization rows because those
never bump the global version.

A database trigger on every compilation input table
(`meta.entity`, `field`, `view`, `patch`, `permission`, `record_rule`,
`customization`, `tenant_module`, `installed_module` — migration `0021`)
sends `NOTIFY meta_changed` with a JSON payload
(`tenant_id`/`entity_key` scope) in the writing transaction, delivered on
commit. One dedicated `asyncpg` connection per process (API lifespan and
worker) listens on the channel, evicts the affected entries, reconnects
with backoff (0.5s to 30s) after a failure, and clears the whole cache
after every reconnect — notifications may have been missed. Bursts
collapse into one scope set (capped; past the cap the entry degrades to
a full eviction, so memory stays bounded). The listener never blocks
request handling: drains are deferred to `loop.call_soon`.

## Debugging a stale cache

1. Compare the `ETag` on `GET /api/v1/meta/{entity}`
   (`"version:fingerprint"`) against `meta.metadata_version` and the
   tenant's `meta.customization` rows. A tenant write that never moved
   the fingerprint went to another tenant (RLS) or another target.
2. A version bump no replica picked up means the `meta-changed-listener`
   task is down — check API/worker logs for `meta_changed listener`.
3. `erp metadata compile --check` compiles every installed entity for
   every tenant and reports `FAIL tenant: entity: [entity][layer] detail`
   with a non-zero exit; run it after any metadata change.
