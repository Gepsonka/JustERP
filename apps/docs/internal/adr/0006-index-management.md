# ADR 0006: Index management for sorts, keyset paging and custom-field filters

Date: 2026-10-31 · Status: accepted · Issue: #173

> **Superseded in part by issue #362 (2026-12-18).** The index functions
> are Python now, in `erp_core.metadata.indexes` (`ensure_field_index`,
> `drop_field_index`, `ensure_custom_field_index`, `drop_custom_field_index`,
> `propose_custom_field_indexes`, `drop_orphan_custom_field_indexes` and
> the naming helpers), with the same registry check, quota, `in_filter`
> rule and identifier validation. The per-role `EXECUTE` grants in
> decision 3 are gone with the `erp_engine` and `erp_worker` roles: who may
> touch the index registry is declared in `erp_core.data.components` (the
> worker and platform components; never the engine). The rest of this
> record stands.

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
  (`ix_<table>_tenant_id_modified`; how the engine's sort matches it is in
  decision 6);
- for each `in_list_view` or `search_field` column field whose type is
  sortable, `(tenant_id, <column> NULLS LAST, id)`
  (`ix_<table>_tenant_id_<column>`; explicit `NULLS LAST` matches the
  engine's `ORDER BY ... ASC NULLS LAST` exactly).

The schema compiler gives them to every entity table (`add_standard_indexes`,
[ADR 0013](0013-generated-module-schemas.md); until December 2026 a database
function did). A singleton has a unique index on `tenant_id` instead of the
plain one. Module fields declared later
are indexed by a `core.ensure_field_index(schema, table, column)` function
called from the metadata sync path (columns are guaranteed to exist:
module migrations run before the sync). The function validates every
identifier against a checked whitelist (`^[a-z_][a-z0-9_]*$`), verifies the
column exists and has an indexable type, and uses dynamic SQL only through
`format()` `%I` placeholders — no unchecked input reaches DDL.

`CREATE INDEX` (not `CONCURRENTLY`) is used inside the migration
transaction: `CONCURRENTLY` cannot run in a transaction block. The
transactional build takes a `SHARE` lock that blocks writes for the
duration of the build, which is fine for small tables; the tenants runbook
covers adding indexes online (`CREATE INDEX CONCURRENTLY` by hand in
`psql`) for large tenants.

> **Update (issue #365, [ADR 0013](0013-generated-module-schemas.md)).** The
> functions named above are Python now (`erp_core.metadata.indexes`), and a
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
`core.ensure_custom_field_index(schema, table, field, fieldtype, tenant)`,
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
  `tenant_id = $tenant AND (custom ->> 'field') IS NOT NULL`.
- Cap: at most 20 per tenant by default, overridable per tenant via
  `core.custom_field_index_quota`. Each index covers one tenant's rows, so
  the write-amplification cost stays bounded.
- Lifecycle: `ensure` registers the index in `core.managed_index` (every
  engine-managed index is attributable; drop functions refuse unmanaged
  names). Column-field indexes are dropped by the metadata sync when the
  field is deactivated; custom-field orphans (customization removed,
  tenant gone) are dropped by the worker job. `ANALYZE` runs after every
  creation.
- Roles: `ensure_*` is executable by the admin path only (revoked from
  `public`, `erp_engine` and `erp_worker`); the worker gets
  `EXECUTE` on the `drop_*` functions only, for orphan cleanup.

### 4. Extended statistics for the JSONB estimate miss, no query rewrite

`ensure_custom_field_index` also creates (once per table/field, shared by
all tenants) an extended-statistics object on the filter expression and
analyzes the table, so the planner learns the expression's value
distribution (the benchmark showed a 16x underestimate: 2,008 rows
estimated vs 32,073 actual even after `ANALYZE`). A query rewrite was
rejected: the filter compiler already emits the simplest sargable form
(`(custom ->> 'tier') = 'gold'`); there is nothing to rewrite it into
short of a generated column, which would be a bigger schema change for no
measured gain. The benchmark experiment measures statistics-only vs
index-only vs both.

### 5. Benchmark and docs

`tools/bench` gains per-field sort scenarios (email, status) and the index
experiment gains statistics arms; the benchmarks page records before/after
numbers with the hardware/Docker caveat. Acceptance: a list sorted by any
`in_list_view` column at 1M rows in one tenant stays under 200 ms p95 on
the benchmark setup, reported honestly even if one case misses.

### 6. A sort names NULLs only where there can be some

_Added by issue #481 (26 December 2026)._ A list shows documents without a
value last, in both directions, and orders ties by `id`. The engine wrote this
as `<column> DESC NULLS LAST, id ASC` for every column. Postgres compares that
with an index by its words, not by the data: `NULLS LAST` does not fit a `DESC`
index (which has NULLs first), even when the column has no NULLs. So the
default list never used its index and sorted all the tenant's rows.

The engine now leaves `NULLS LAST` out when the table declares the column
`NOT NULL`. It asks the table (`pg_attribute`), not the metadata: a field's
`column` block and a tenant's override make `required` differ from it. On such a
column a cursor also becomes a range the index can start at, so a deep page
costs what the first one does. No index changed.

| Sort                                           | How the index serves it                                                                       |
| ---------------------------------------------- | --------------------------------------------------------------------------------------------- |
| Default (`-modified_at`)                       | Read in order from `(tenant_id, modified_at DESC, id)`, for every entity and for child rows   |
| Indexed column, ascending                      | Read in order. Paging starts at the cursor if the column is `NOT NULL`, else at the first row |
| Indexed `NOT NULL` column, descending          | Read backwards; only documents with the same value are sorted by `id`                         |
| Indexed column that can be empty, descending   | Not served: the tenant's rows are sorted                                                      |
| `name`, `modified_at` ascending                | Read in order; only equal values are sorted by `id`                                           |
| Column without an index (`-created_at`)        | Not served: the tenant's rows are sorted (decision 2)                                         |
| Field of a linked document (`customer.status`) | Not served: the value comes from a subquery per row                                           |
| Custom field                                   | Refused (decision 2)                                                                          |
| Several fields, or paging by offset            | The list has neither                                                                          |

`apps/api/tests/test_list_sorts.py` checks the plan of the default list of every
entity, and of the sort each list view opens with, with sorting made expensive:
the answer does not depend on the number of rows.

**Alternative: `DESC NULLS LAST` in the index.** It serves the default sort too,
but not `modified_at` ascending, nor the module code that writes a plain
`ORDER BY modified_at DESC`, and it does nothing for the other columns.

**What it changes**, measured on 26 December 2026 with 100,000 customers in each
of two tenants and the queries the engine sends (first page of 20, median of 7
runs of `EXPLAIN ANALYZE`, load about 8 on 10 cores):

| List                                                 | Before  | After   |
| ---------------------------------------------------- | ------- | ------- |
| Default                                              | 26 ms   | 0.05 ms |
| Default, page 1,001                                  | 25 ms   | 0.06 ms |
| Default, `status = Active`                           | 20 ms   | 0.07 ms |
| By name of the customer, descending                  | 29 ms   | 0.09 ms |
| By name of the customer, page 1,001                  | 14 ms   | 0.05 ms |
| By status, descending (three values)                 | 29 ms   | 20 ms   |
| By email, descending (can be empty)                  | 29 ms   | 28 ms   |
| "Only own documents", user owns 30%                  | 22 ms   | 0.10 ms |
| "Only own documents", user owns 51 documents         | 18 ms   | 18 ms   |
| "Only own documents", user owns 50 and 20 are shared | 19 ms   | 19 ms   |
| No role, only 20 shared documents                    | 0.05 ms | 0.06 ms |

**What gets slower: a filter whose matches are all long-unchanged documents.**
Postgres knows how many documents match, but assumes they are spread evenly over
`modified_at`. So it walks the default-sort index and expects a page of matches
soon. When they are all at the old end, or there are none, it walks through
almost all the tenant's rows. This happens on ordinary indexed fields and with
"only own documents" too. Better row estimates do not help with the old
documents: the number is right there, the even spread is not.

The reviewer of PR #496 measured this on 26 December 2026, before and after the
change (best of 7 to 9 runs). The documents with `status = Inactive` are the 1%
unchanged for longest, and `status` has an index:

| List, default sort                                          | Before | After  |
| ----------------------------------------------------------- | ------ | ------ |
| `status = Inactive`, 150,000 customers                      | 2.3 ms | 89 ms  |
| `status = Inactive`, 600,000 customers                      | 5.6 ms | 538 ms |
| "Only own documents", user owns the oldest 1%, 150,000      | 28 ms  | 86 ms  |
| "Only own documents", user owns the oldest 1%, 600,000      | 55 ms  | 491 ms |
| `created_at` before an old date, 150,000                    | 33 ms  | 88 ms  |
| Two filters that exclude each other, 150,000                | 25 ms  | 98 ms  |
| Child rows, user owns the oldest 1% of the parents, 150,000 | 23 ms  | 98 ms  |

A single run with part of the data outside Postgres' cache took 588 ms at 150,000
rows. The cost is at most one walk through the tenant's rows, so it grows with
the tenant.

Indexes on `(tenant_id, status, modified_at DESC, id)` and
`(tenant_id, owner_id, modified_at DESC, id)` would help: with both, the two
lists with 600,000 customers took the reviewer 0.9 ms. They cost more work per
write and are left to a ticket of their own.

Custom fields, also measured by the reviewer, who gives no number of rows for
these:

| Filter on a custom field, default sort             | Before      | After         |
| -------------------------------------------------- | ----------- | ------------- |
| Indexed number, flag or text, rare or absent value | 1 to 2.5 ms | 1 to 2.5 ms   |
| Indexed number, common value                       | 35 ms       | 2 ms          |
| Indexed text, common value                         | 16 ms       | 2 ms          |
| Field without an index, nothing matches            | about 40 ms | 105 to 120 ms |

Link fields were not part of that measurement.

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
- pgTAP asserts index presence per flagged field, role grants, and the
  naming scheme.

## Open questions

- None for v0. If a tenant's volume makes an unindexed sort miss §24, the
  revisit trigger in decision 2 applies.
