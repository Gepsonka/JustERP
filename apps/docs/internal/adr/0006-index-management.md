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
>
> **Decision 3 changed by issues #482 and #505 (2026-12-26).** The expression
> is `JSON_VALUE` instead of a cast, a deleted field's index goes at once, and
> a field index has the 5-second limit too.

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
- Definition: partial btree on the exact expression of the filter, with the
  predicate `tenant_id = '<tenant>' AND <expression> IS NOT NULL`. The
  expression is `(custom ->> 'field')` for the text family and
  `CASE WHEN tenant_id = '<tenant>' THEN JSON_VALUE(custom, 'strict $."field"' RETURNING ...) END`
  for the rest. One function, `erp_core.custom_values.custom_value`, builds it
  for the index and for every query. In a query the tenant is a parameter;
  Postgres plans each statement with its values, so the two match.
- Why the tenant is in the expression (#474): the same field can be a number
  for one tenant and a text for another, and a cast that meets the text fails
  the statement and shows the text in the error. A `tenant_id` condition beside
  the cast does not prevent that. Postgres promises no order for the conditions
  of a table, and when the bitmap of a bitmap scan outgrows `work_mem`, it
  checks the index's condition again for every row of a page, before the
  tenant. `CASE` evaluates the cast only for the tenant's own rows. The tenant
  SQL guard finds the usual casts of a custom value made any other way: it fails
  them in tests and CI, and logs them in production.
- Why `JSON_VALUE` and not a cast (#482): it gives NULL for a value that does
  not fit the type, where a cast fails the whole statement. The path also leaves
  out what Postgres can read but an answer cannot hold, such as `NaN`,
  `infinity` or the year 12026. Reading 500,000 rows took 85 ms against 83 ms
  for a whole number, 205 ms against 111 ms for a decimal, and 250 ms against
  202 ms for a date (26 December 2026). An index with the older cast is not used
  by any query: drop it and create it again.
- Types: text family, numbers, `check` and `link`. A `date`, `datetime` or
  `time` field is refused and never proposed: reading a date from text depends
  on session settings, and Postgres indexes only expressions that do not. Such
  a field stays filterable without an index.
- Cap: at most 20 per tenant by default, overridable per tenant via
  `core.custom_field_index_quota`. Each index covers one tenant's rows, so
  the write-amplification cost stays bounded.
- Price of the cap: Postgres looks at every index and statistics object of a
  table when it plans a query on it, whichever tenant asks. Planning a lookup by
  id took 0.4 ms with 100 custom-field indexes on the table and 1.2 ms with
  their statistics too; with 500 it took 3 and 5 ms. That is about 0.01 ms per
  index for every query. 100 tenants that all use their cap have 2,000 indexes,
  about 20 ms. Weigh that before you raise a cap on a shared table.
- One transaction per request: index, statistics object and registry row all
  succeed or none stays. Writes to the table wait until it ends. The functions
  refuse a connection with an open transaction, whose end they cannot see.
- `ANALYZE` follows after the commit, if the statistics object has no data yet.
  It takes longer with every number index on the table (11 s with 500 of them),
  and inside the transaction all tenants' writes would wait for it. If it fails,
  or the process dies before it, the index is valid, registered and used; only
  its row estimates are rough. The log says so, and the same request again, or
  the next autovacuum of the table, makes up for it.
- Five seconds: if the table is still in use after that (an open transaction
  that wrote to it), the request changes nothing and says to try again. Without
  the limit, every later write would wait behind the request. A deadlock with
  another index build gives the same answer. Dropping has the same limit, and
  the worker leaves an orphan on a busy table to its next run.
- One request at a time: creating, `ANALYZE` and dropping each take a table lock
  on `core.managed_index` that only another of them waits for. So a request
  waits for a running `ANALYZE` there, and not at the table, where it would hold
  up every write. The second request for the same field gets
  the index the first one built, and two requests cannot pass the cap together.
- Lifecycle: `ensure` registers the index in `core.managed_index` (every
  engine-managed index is attributable; drop functions refuse unmanaged
  names). Column-field indexes are dropped by the metadata sync when the
  field is deactivated. The index of a custom field is dropped by a worker job
  right after the field is deleted (`core.drop_custom_field_index`); the nightly
  job drops what is left (the table was busy, tenant gone). An index whose field
  was created again with another type is replaced. Two clean-ups can run at once:
  an index the other one dropped is done.
- Field indexes in the metadata sync: one that is registered and present takes no
  lock on the table. A new one waits 5 seconds at most, then the sync fails with
  "try again" and the module's upgrade can be repeated (#505).
- Access: `erp_core.data.components` declares who may touch the index
  registry: the worker and the platform components, never the engine that
  serves requests.

### 4. Extended statistics for every indexed field, no query rewrite

`ensure_custom_field_index` also creates a statistics object. Without one
Postgres guesses the same share of rows for every value (0.5% for `=`, a third
for `>`), because it makes no row estimates from the statistics of a partial
index.

Statistics cover the whole table and cannot have a `WHERE`, so an object on a
bare cast would cast the values of every tenant: one tenant's `gold` in a field
another tenant declared as a number stopped `ANALYZE` for all of them (#474).

- A text field has one object per table and field on `custom ->> 'field'`,
  shared by all tenants. It goes with the last index of the field.
- A number, flag or link has the tenant in its expression, so each tenant has
  an object of its own, named like the index and dropped with it. It covers
  `tenant_id` and the expression together. On the expression alone, Postgres
  would count the tenant's share of the table twice and expect far too few rows
  for a small tenant. For common values the object avoids that; for a range of
  a small tenant the estimate stays too low. It gathers the list of common
  values only (`mcv`): the estimates are as good as with the other kinds, and
  every `ANALYZE`, also autovacuum's, pays for each kind.

Measured on 26 December 2026 with 100,000 customers in each of two tenants and
the list queries the engine generates (first page of 20, median of 7 runs of
`EXPLAIN ANALYZE`, `est.` is the estimated number of matches). The machine was
busy, so only the large differences mean something:

| Filter and sort                     | Matches | Bare cast, statistics on text only | Tenant in the expression, own statistics |
| ----------------------------------- | ------- | ---------------------------------- | ---------------------------------------- |
| text = common value, default sort   | 7,964   | 7.0 ms                             | 5.9 ms                                   |
| text = rare value, sorted by name   | 109     | 0.1 ms (est. 120)                  | 0.1 ms (est. 86)                         |
| number = common value, default sort | 19,850  | 14 ms (est. 500)                   | 11 ms (est. 20k)                         |
| number = rare value, default sort   | 39      | 0.1 ms                             | 0.1 ms                                   |
| number > middle, default sort       | 22,984  | 15 ms (est. 33k)                   | 11 ms (est. 12k)                         |
| number = rare value, sorted by name | 39      | 37 ms (est. 500)                   | 0.1 ms (est. 21)                         |
| number > rare bound, sorted by name | 100     | 12 ms (est. 33k)                   | 0.2 ms (est. 54)                         |
| flag = true (2%), sorted by name    | 1,335   | 0.6 ms (est. 50k)                  | 0.9 ms (est. 1,220)                      |
| text and rare number, default sort  | 35      | 4.2 ms                             | 0.3 ms                                   |

The tenant in the expression costs nothing measurable. An estimate matters when
the list is also sorted by an indexed column: with a wrong one Postgres walks
that index and expects to find a page of matches soon, which for a rare value
means reading all rows of the tenant.

The opposite mistake costs less. In a separate table with 2% of a million rows
for the tenant, `number > 500` matched 7,003 rows, 159 were expected, and the
sorted page took 6 ms instead of 0.05 ms, because Postgres read and sorted the
matches; the rare values took 0.02 ms instead of 10 ms.

A query rewrite was rejected for the estimates: the filter compiler already
emits the simplest form an index can serve (`(custom ->> 'tier') = 'gold'`).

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
- Metadata sync creates the missing index of each flagged field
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
