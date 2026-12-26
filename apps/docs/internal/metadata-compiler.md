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
   `kanban` and `calendar` views are served exactly as stored — the
   compiler never synthesizes them, so an entity without that layout
   simply offers no such view.
2. **Module patches** — `meta.patch` rows applied in module dependency
   order, restricted to the tenant's enabled modules (exactly its
   `meta.tenant_module` `enabled` rows plus the always-present kernel; a
   tenant with no rows gets the kernel only, never "every installed
   module" — the same strict rule as navigation and the module routes).
   `entity_patch` rows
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
tighten-only). Workflows **are** part of the document: the module row in
`meta.workflow` plus the tenant's `workflow` customization compile into
`CompiledEntity.workflow` (see [Workflow engine](workflows.md)).

## Derived artifacts

All three read the compiled document and nothing else, so they cannot
disagree about where a field lives:

- the Pydantic write model (`apps/api/src/erp_api/models.py`),
- the SQL column map (`sql_column_map`: real `column`s, `custom` JSONB
  fields, and `children` table targets),
- the Zod-ready schema description the frontend builds its forms from
  (`packages/engine-web/src/schema.ts`: every field carries name, type,
  label, required, read-only, options, link target, and default).

## Tree entities (issue #263)

A `tree: {parent, max_depth?}` block in the entity definition compiles
to `CompiledEntity.tree` (`TreeConfig`: the self-link parent column and
the depth limit, default 32). The sync validates the declaration (the
parent is a stored `link` to the entity itself; never a child table or
a singleton) and re-checks it against the final field list here, so a
module patch or tenant customization that drops or retargets the parent
fails the compile with `[entity][tree]` instead of corrupting tree
reads. The compiled document is what the API's filter layer builds the
recursive CTE from (`TreeScope`: schema, table, parent column, depth)
and what the web filter builder reads to offer `descendant_of`.

The sync is also the engine DDL path for trees: after module
migrations add the parent column, it installs
`core.apply_tree_standards` (the `(tenant_id, parent)` index) for
declared trees and drops the index when the block goes away — tables
that do not exist yet are skipped, so metadata-only sync callers never
fail. A sync that changed the catalog reloads the kernel's document rules
(`erp_core.kernel.document_guards`), so the tree rule applies to the new
declaration in the same process; other processes reload after the
`meta_changed` notification.

## Cache and invalidation

An in-process LRU (512 entries) keyed by
`(tenant_id, entity_key, metadata_version, customization_fingerprint)`.
The fingerprint covers the tenant's own customization rows because those
never bump the global version.

A kernel after-write hook on every compilation input table
(`meta.entity`, `field`, `view`, `patch`, `permission`, `record_rule`,
`workflow`, `customization`, `tenant_module`, `installed_module`;
`erp_core.kernel.meta_changed`, issue #361, no database trigger) publishes
`meta_changed` with a JSON payload (`tenant_id`/`entity_key`/`module`
scope) through `erp_core.data.publish`: the message goes out after the
writing transaction commits, never for a rolled-back one, and one
transaction sends one message (its scopes merged into the narrowest one
covering them all, a field they disagree on becomes null). A metadata
sync that changed rows adds one naming the module, which evicts
everything. Writes outside the write layer publish nothing, so every
writer goes through it (`erp_core.data.writes`, §6.7). One dedicated `asyncpg` connection per process (API lifespan and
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
   the fingerprint went to another tenant or another target.
2. A version bump no replica picked up means the `meta-changed-listener`
   task is down — check API/worker logs for `meta_changed listener`.
3. `erp metadata compile --check` compiles every installed entity for
   every tenant and reports `FAIL tenant: entity: [entity][layer] detail`
   with a non-zero exit; run it after any metadata change.

## Customization layers (tenant safety rules)

Tenant customizations live in `meta.customization` as separate layers, so
a module upgrade never overwrites them (normative: `ARCHITECTURE.md` §8;
code: `packages/erp-core/src/erp_core/metadata/customizations.py`).

### Kinds and payloads

Every row names a `kind` from an explicit registry; writing an unknown
kind or a malformed payload is rejected at write time with an error
naming the kind and the property — never at compile time.

| Kind                                            | What it does                                                    | Consumer                                  |
| ----------------------------------------------- | --------------------------------------------------------------- | ----------------------------------------- |
| `custom_field`                                  | Adds a field stored in `custom` JSONB                           | Compiler layer 3                          |
| `property_override`                             | Changes one property of an existing field (or the entity label) | Compiler layer 3, via the patch engine    |
| `view_patch`                                    | Moves, hides, inserts, or regroups layout elements              | Compiler layer 3                          |
| `naming_override`                               | Replaces the naming series                                      | Compiler (`naming`)                       |
| `permission_rule`                               | Narrows role grants (subset of the module grant)                | `PermissionStore.for_entity`, per request |
| `record_rule`                                   | Adds a row-level filter, ANDed with module rules                | `PermissionStore.for_entity`, per request |
| `workflow`                                      | Replaces the module approval flow (ceiling-checked)             | Compiler layer 3 (`workflow`)             |
| `print_format`, `report`, `automation`, `theme` | Stored, listed, never applied yet                               | None (reserved)                           |

### Tighten-only table

A tenant can never loosen a module constraint. The rule per property
lives in one table (`TIGHTENING_RULES`: property, direction, validator)
enforced at compile time AND at write time through the same function
(`check_tightening`):

| Property                                        | Direction    | Rule                                        |
| ----------------------------------------------- | ------------ | ------------------------------------------- |
| `required`, `read_only`, `unique`               | tighten-only | May turn on, never off                      |
| `permlevel`                                     | tighten-only | May rise, never fall                        |
| `max_length` (in `options`)                     | tighten-only | May fall, never rise                        |
| `choices` (in `options`)                        | tighten-only | May narrow, never widen                     |
| `type`, `target`, `storage`                     | immutable    | May only be restated unchanged              |
| `label`, `default`, `in_list_view`, `in_filter` | free         | Display and defaults never constrain writes |

Permission and record rules tighten by construction: tenant rights are
intersected with the module grant (anything above the module ceiling is
rejected at write time by `check_permission_ceiling`), and every record
rule is ANDed, so a tenant rule can only narrow.

### Orphans

When an upgrade removes a target (entity, field, view) that a
customization points at, the customization becomes an orphan: it stays
stored, is skipped by the compiler with a recorded warning (never a
crash, never silently applied to something else), and is flagged
(`meta.customization.is_orphaned`, migration `0022`). If a later upgrade
restores the target, the flag clears and the customization applies again.

What protects documents is never dropped on the flag alone (#424):

| Kind                             | When it no longer fits                                                                                                                                                                                                                                                     |
| -------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `workflow`                       | The compiler judges it on every compile (`check_tenant_workflow`), whatever the flag says. An invalid one sets `CompiledEntity.workflow_problem`, and no document of the entity moves ([Workflow engine](workflows.md#an-invalid-workflow))                                |
| `property_override`              | Skipped only while its field is really gone. A field a module patch adds counts for the tenants that enabled the module; a lock flagged while that module was off applies again once it is on. An override that breaks a tighten-only rule fails the compile of the entity |
| `permission_rule`, `record_rule` | Always loaded; the permission store ignores the flag. A record rule whose field is gone does not compile, so the query is refused                                                                                                                                          |

- `erp modules upgrade` refreshes the flags after every sync and prints
  each newly orphaned or revived row as a warning.
- `erp metadata compile --check` reports orphans as `WARN` lines (exit
  stays zero unless a real `FAIL` exists). An invalid workflow is a `FAIL`.
- `erp metadata orphans [--tenant <slug>]` lists flagged rows for an
  admin to fix or delete.
- The custom-fields API marks orphaned rows (`orphaned: true`).

### User preferences (layer 4)

`core.user_view_settings` (kernel entity, platform migration `0049`) stores
one row per `(tenant, user, entity, view)`: visible column order, named
saved filters (filter DSL, validated against the compiled entity's
fields), and default sort. API: `GET` and `PUT`
`/api/v1/meta/{entity}/views/{view_type}/preferences` serve the caller's
own settings only. Preferences are NOT part of the compiled metadata or
its ETag; the frontend fetches them separately.
