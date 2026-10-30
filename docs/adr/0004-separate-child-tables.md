# ADR-0004: Separate child tables over JSONB arrays

- Date: 2026-10-30
- Status: accepted
- Deciders: framework team
- Supersedes: none
- Superseded by: none

## Context

[§7](../../ARCHITECTURE.md#7-metadata-system) stores custom fields as JSONB
on the parent row, which raised the question for one-to-many sub-records
(sales order lines, BOM items): nest them as JSONB arrays, or give them
their own tables? JSONB arrays are simpler to sync and version, but cannot
be indexed per line, cannot carry their own RLS-independent lifecycle, and
make partial updates rewrite the whole parent.

## Decision

One-to-many child records live in separate tables with a composite primary
key `(tenant_id, parent_id, name)` and cascade delete. JSONB stays for
scalar custom fields only ([§6.5](../../ARCHITECTURE.md#65-custom-field-storage-and-indexing)),
never for record collections; the generic API wraps line changes in the
parent transaction ([§12](../../ARCHITECTURE.md#12-generic-api)).

## Alternatives considered

- **JSONB arrays on the parent:** rejected — no per-line indexing, whole-row
  rewrites on every line change, and audit/versioning becomes parent-level
  noise.
- **Generic EAV line table shared across entities:** rejected — loses foreign
  keys, per-entity constraints, and readable SQL.

## Consequences

- More tables, but each is a plain relational table: normal indexes, normal
  RLS, normal migrations. The `create_entity_table` helper owns the pattern.
- Migration 0014/0015 fixed the first generation of child triggers — the
  pattern's sharp edges are in trigger messaging, not the model.

## Open questions

None.
