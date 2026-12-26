# ADR-0004: Separate child tables over JSONB arrays

- Date: 2026-10-30
- Status: accepted
- Deciders: framework team
- Supersedes: none
- Superseded by: none

## Context

[§7](/root/ARCHITECTURE#7-metadata-system) stores custom fields as JSONB
on the parent row, which raised the question for one-to-many sub-records
(sales order lines, BOM items): nest them as JSONB arrays, or give them
their own tables? JSONB arrays are simpler to sync and version, but cannot
be indexed per line, cannot carry their own independent lifecycle, and
make partial updates rewrite the whole parent.

## Decision

One-to-many child records live in separate tables with a composite primary
key `(tenant_id, parent_id, name)` and cascade delete. JSONB stays for
scalar custom fields only ([§6.5](/root/ARCHITECTURE#65-custom-field-storage-and-indexing)),
never for record collections; the generic API wraps line changes in the
parent transaction ([§12](/root/ARCHITECTURE#12-generic-api)).

## Alternatives considered

- **JSONB arrays on the parent:** rejected — no per-line indexing, whole-row
  rewrites on every line change, and audit/versioning becomes parent-level
  noise.
- **Generic EAV line table shared across entities:** rejected — loses foreign
  keys, per-entity constraints, and readable SQL.

## Consequences

- More tables, but each is a plain relational table: normal indexes, normal
  constraints, normal migrations. The schema compiler
  ([ADR 0013](0013-generated-module-schemas.md)) owns the pattern.

  > Update (#343, Dec 2026): the original text said "normal RLS". Tenant
  > isolation no longer uses Postgres row-level security; the engine scopes every
  > statement with `tenant_id` and child tables keep composite `(tenant_id, id)`
  > foreign keys.

  > Update (#365, Dec 2026): the entity compiler owns the pattern now
  > ([ADR 0013](0013-generated-module-schemas.md)). The primary key is `id`, and
  > `(tenant_id, parent_id)` is a foreign key to the parent with
  > `ON DELETE CASCADE`.

- Migration 0014/0015 fixed the first generation of child triggers — the
  pattern's sharp edges are in trigger messaging, not the model.

## Open questions

None.
