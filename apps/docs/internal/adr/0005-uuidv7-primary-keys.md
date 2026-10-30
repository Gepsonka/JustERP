# ADR-0005: UUIDv7 primary keys

- Date: 2026-10-30
- Status: accepted
- Deciders: framework team
- Supersedes: none
- Superseded by: none

## Context

Every entity table needs a primary key that is globally unique (tenant
merges, offline-created rows, cross-database references), unguessable (no
sequential IDs in URLs), and index-friendly (no random-UUID page splits).
`serial`/`bigserial` fail the first two; `gen_random_uuid()` fails the
third; ULIDs are time-ordered but non-standard in Postgres.

## Decision

Primary keys are UUIDv7 via `core.uuid_v7()`: time-ordered, so inserts
cluster and btree fragmentation stays low, while remaining unguessable and
merge-safe. Tenancy joins compound on `(tenant_id, id)`; the leading
`tenant_id` keeps per-tenant access local.

## Alternatives considered

- **bigserial:** rejected — guessable, and sequences collide on merge.
- **UUIDv4 (`gen_random_uuid()`):** rejected — random insertion order
  fragments PK indexes under write load.
- **ULID strings:** rejected — larger keys, non-native type, weaker tooling.

## Consequences

- All PK/FK columns are `uuid`; application code treats IDs as opaque
  strings and never assumes ordering beyond rough recency.
- Anything parsing IDs as integers (spreadsheets, external integrations)
  must be adapted at the boundary.

## Open questions

None.
