# ADR 0006: Index management for sorts, keyset paging and custom-field filters

Date: 2026-10-31 · Status: accepted · Issue: #173

> **Superseded in part by issue #362 (2026-12-18).** The index functions
> are Python now, in `erp_core.metadata.indexes` (`ensure_field_index`,
> `drop_field_index`, `ensure_custom_field_index`, `drop_custom_field_index`,
> `propose_custom_field_indexes`, `drop_orphan_custom_field_indexes` and
> the naming helpers), with the same registry check, quota, `in_filter`
> rule and identifier validation.
>
> **Decision 4 changed by issue #474 (2026-12-26).** Statistics never cast
> values: only text fields have them. The old object cast the values of every
> tenant to the type one tenant had chosen.

## Context

The 1M-row benchmark (#14, `performance/benchmarks.md`) found the list
endpoint meets the §24 target (p95 under 200 ms) on typical runs, but the
one structural cost is sorting and keyset paging by a column without a
matching per-tenant index (the name-sort scenario runs a parallel
sequential scan), and filters on custom fields (JSONB expressions) get
poor row estimates. `ARCHITECTURE.md` §6.5 requires indexes for the
engine's default access paths; §24 sets the latency target.

## Decision

### 1. Default access-path indexes

Every entity table gets, in addition to the existing
`ix_<table>_tenant_id` index:

- `(tenant_id, id)` for keyset paging (`ix_<table>_tenant_id_id`);
- `(tenant_id, modified_at DESC, id)` for the default sort
  (`ix_<table>_tenant_id_modified`; `modified_at` is never null so no
  explicit null ordering is needed);
- for each `in_list_view` or `search_field` column field whose type is
  sortable, `(tenant_id, <column> NULLS LAST, id)`
  (`ix_<table>_tenant_id_<column>`; explicit `NULLS LAST` matches the
  engine's `ORDER BY ... ASC NULLS LAST` exactly).

The schema compiler gives them to every entity table (`add_standard_indexes`,
[ADR 0013](0013-generated-module-schemas.md); until December 2026 a database
function did). A singleton has a unique index on `tenant_id` instead of the
plain one. Module fields declared later
are indexed by `ensure_field_index(conn, schema, table, column)`,
called from the metadata sync path (columns are guaranteed to exist:
module migrations run before the sync). The function validates every
identifier against a checked whitelist (`^[a-z_][a-z0-9_]*$`) and verifies the
column exists and has an indexable type, so no unchecked input reaches DDL.

`CREATE INDEX` (not `CONCURRENTLY`) is used inside the migration
transaction: `CONCURRENTLY` cannot run in a transaction block. The
transactional build takes a `SHARE` lock that blocks writes for the
duration of the build, which is fine for small tables; the tenants runbook
covers adding indexes online (`CREATE INDEX CONCURRENTLY` by hand in
`psql`) for large tenants.

> **Update (issue #365, [ADR 0013](0013-generated-module-schemas.md)).** A
> module's default indexes are part of its generated migrations. A link with a
> foreign key already has the index `(tenant_id, <link>, id)` from its
> migrations. The metadata sync looks for an index with exactly those keys and
> then creates none, so one index serves the foreign key, the filter and paging.

### 2. Sorting by a column without a matching index: allowed

Alternatives considered: (a) a 400 that lists the indexed sort fields, (b)
a bounded offset fallback. Both were rejected for v0:

- The benchmark shows unindexed sorts still meet §24 at 1M rows on the
  benchmark setup (name sort p95 112–128 ms typical, 265 ms worst under an
  I/O storm); the failure mode is variance, not a missed target.
- A 400 would break linking sorts (`order_by=a.b`, issue #25, exercised by
  `test_links.py`) and standard sorts (`-created_at`, exercised by
  `test_isolation.py`) that have no dedicated index and need none at this
  scale.
- A bounded offset fallback does not fix the underlying sort cost and adds
  a second paging semantic to the contract.

So the list endpoint keeps accepting every sortable column. Sorting by a
custom field without an index stays a 400 (`custom fields cannot sort in
v0`): custom-field expressions are never indexed by default, and their
sort cost is unbounded. The 400 messages now list the indexed sort fields
so callers know what to use. Revisit trigger: if an unindexed-column sort
exceeds the §24 target at a tenant's row volume, prefer adding the
per-field index (decision 1 covers `in_list_view` columns) over
restricting the endpoint.

### 3. Per-tenant partial expression indexes for custom-field filters

Who creates them: an explicit admin-only service function,
`ensure_custom_field_index(conn, schema, table, field, fieldtype, tenant_id)`,
plus the worker's daily maintenance job, which only _proposes_ candidates
(rows in `core.custom_field_index_proposal`) and drops orphans. Nothing is
created on the request path: index builds take locks and blow up tail
latency if done inline.

- Naming: `<readable>_<digest>_<tenant32>`, for example
  `customer_cf_tier_210f549772_a1b2c3d4e5f67890abcdef1234567890`. `<tenant32>` is the whole tenant id: ids are time-ordered,
  so a shortened one is the same for tenants created close together (#455).
  `<readable>` is `<table>_cf_<field>` cut to 19 characters, and `<digest>`
  (10 hex digits of SHA-256) tells apart table and field pairs that read the
  same after that. The engine finds an index through `core.managed_index` by
  tenant, table and field, never by rebuilding its name; the registry also
  tells who an index belongs to. Per-field column indexes (engine-internal)
  use deterministic hash truncation.
- Definition: partial btree on the exact filter expression
  (`(custom ->> 'field')` for text-family types, `CAST(... AS ...)` for
  the rest, mirroring the filter compiler) with predicate
  `tenant_id = $tenant AND (custom ->> 'field') IS NOT NULL`. Postgres
  checks the predicate before it computes the expression, when it builds or
  updates the index and in `ANALYZE`, so the cast only meets that tenant's
  values.
- Types: text family, numbers, `check` and `link`. A `date`, `datetime` or
  `time` field is refused and never proposed: reading a date from text depends
  on session settings, and Postgres indexes only expressions that do not. Such
  a field stays filterable without an index.
- Cap: at most 20 per tenant by default, overridable per tenant via
  `core.custom_field_index_quota`. Each index covers one tenant's rows, so
  the write-amplification cost stays bounded.
- One transaction per request: index, statistics, registry row and `ANALYZE`
  all succeed or none stays. Writes to the table wait until it ends.
- One request at a time: each takes a table lock on `core.managed_index` that
  only another request waits for. The second request for the same field gets
  the index the first one built, and two requests cannot pass the cap together.
- Lifecycle: `ensure` registers the index in `core.managed_index` (every
  engine-managed index is attributable; drop functions refuse unmanaged
  names). Column-field indexes are dropped by the metadata sync when the
  field is deactivated; custom-field orphans (customization removed,
  tenant gone) are dropped by the worker job. `ANALYZE` runs after every
  creation.
- Access: `erp_core.data.components` declares who may touch the index
  registry: the worker and the platform components, never the engine that
  serves requests.

### 4. Extended statistics for text fields only, no query rewrite

For a text field `ensure_custom_field_index` also creates a statistics object
on `custom ->> 'field'`, once per table and field and shared by all tenants.
Without it Postgres guesses the same share of rows for every value (0.5% for
`=`, a third for `>`), because it makes no row estimates from the statistics of
a partial index.

Statistics cover the whole table and cannot have a `WHERE`. An object on
`CAST(custom ->> 'field' AS ...)` therefore casts the values of every tenant,
and one tenant's `gold` in a field another tenant declared as a number stops
`ANALYZE` for all of them and shows up in the error (#474). So the other types
get no statistics.

What that costs, measured on 26 December 2026 with 100,000 customers in each
of two tenants and the list queries the engine generates (first page of 20,
median of 7 runs of `EXPLAIN ANALYZE`, `est.` is the estimated number of
matches). The machine was busy, so only the large differences mean something:

| Filter and sort                     | Matches | Index only       | And statistics on the text | And statistics on the cast |
| ----------------------------------- | ------- | ---------------- | -------------------------- | -------------------------- |
| text = common value, default sort   | 7,963   | 7.0 ms           | 6.7 ms                     | 9.8 ms                     |
| text = rare value, default sort     | 80      | 0.1 ms           | 0.1 ms                     | 0.1 ms                     |
| text = rare value, sorted by name   | 80      | 30 ms (est. 501) | 0.1 ms (est. 96)           | 0.1 ms (est. 97)           |
| text = absent value, sorted by name | 0       | 80 ms (est. 501) | 0.01 ms (est. 1)           | 0.01 ms (est. 1)           |
| number = common value, default sort | 19,733  | 12 ms            | 12 ms                      | 14 ms                      |
| number = rare value, default sort   | 56      | 0.1 ms           | 0.1 ms                     | 0.1 ms                     |
| number > rare bound, default sort   | 88      | 0.2 ms           | 0.2 ms                     | 0.1 ms                     |
| number = rare value, sorted by name | 56      | 42 ms (est. 501) | 42 ms (est. 495)           | 0.1 ms (est. 44)           |
| number > rare bound, sorted by name | 88      | 20 ms (est. 33k) | 20 ms (est. 33k)           | 0.1 ms (est. 98)           |
| flag = true (2%), sorted by name    | 1,310   | 2.6 ms           | 1.5 ms                     | 1.1 ms                     |
| text and rare number, default sort  | 36      | 5.2 ms           | 4.5 ms                     | 0.7 ms                     |

The index itself decides most plans. An estimate matters when the list is also
sorted by an indexed column: Postgres then walks that index and expects to find
a page of matches soon, which for a rare value means reading all rows of the
tenant. Statistics on the text avoid that for text fields. For numbers, flags
and links the loss stays, at most one walk through the tenant's rows. To win it
back, the filter, the index and the statistics would all need an expression
that is defined for every text; that is a change of the filter compiler, not
made here.

A query rewrite was rejected for the estimates: the filter compiler already
emits the simplest form an index can serve (`(custom ->> 'tier') = 'gold'`).

List queries have the cast too, next to `tenant_id = $1`. Postgres evaluates
the conditions of one table cheapest first, and comparing the tenant is cheaper
than any cast, so other tenants' values are not cast. That is how Postgres 17
behaves, not a promise it documents; `test_isolation.py` checks it for every
type.

### 5. Benchmark and docs

`tools/bench` gains per-field sort scenarios (email, status) and the index
experiment gains statistics arms; the benchmarks page records before/after
numbers with the hardware/Docker caveat. Acceptance: a list sorted by any
`in_list_view` column at 1M rows in one tenant stays under 200 ms p95 on
the benchmark setup, reported honestly even if one case misses.

## Alternatives

- `CONCURRENTLY` in migrations: impossible inside a transaction block;
  kept out, documented in the runbook instead.
- Automatic creation on the request path after N slow queries: rejected —
  lock risk on the hot path and unbounded index growth.
- Generated columns for custom fields: bigger schema/contract change,
  no measured need; partial expression indexes cover the filter case.
- 400 for unindexed sorts: rejected (see decision 2).

## Consequences

- New tables automatically carry the three index families.
- Metadata sync performs idempotent `CREATE INDEX` per flagged field
  (fast on empty/small tables; large-module upgrades follow the runbook).
- The worker proposes, the admin disposes: custom-field index coverage
  grows through an auditable proposal table, never implicitly.
- `packages/erp-core/tests/test_index_management.py` and
  `test_metadata_indexes.py` test the rules and the naming scheme; pgTAP
  (`db/tests/019_entity_indexes_test.sql`) asserts the default indexes and that
  no index helper is left in SQL.

## Open questions

- None for v0. If a tenant's volume makes an unindexed sort miss §24, the
  revisit trigger in decision 2 applies.
