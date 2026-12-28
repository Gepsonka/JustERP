---
title: "Benchmarks: 1M-row seed"
sidebar_position: 1
---

# Benchmarks: seeded 1M-row performance (issue #14)

Validates the [§24](/root/ARCHITECTURE#24-performance-and-scaling)
targets — list p95 \< 200 ms at 1M rows, save p95 \< 300 ms — on seeded
data before building further. Raw machine-readable results live next to
the tool at `tools/bench/results/` (`benchmark-seed42.json` for runs A/B,
`benchmark-seed42-r2.json` for run C, `index-experiment-seed42.json`,
`benchmark-issue481-before.json` and `-after.json` for runs E and F).

## Method

The API app runs **in-process** with the request context stubbed exactly
like the API tests do (`RequestContext` injected via
`app.dependency_overrides`, see `apps/api/tests/test_resource.py`), and
requests go through `httpx.ASGITransport`. That measures the whole engine
path — routing, permissions, query building, Postgres, hooks, audit
trigger, outbox and naming allocation — minus TCP and JWT verification,
which are small and constant. Rate limiting is disabled for the run: the
per-principal bucket (1000 req/min) is flood protection, not the measured
path, and every in-process request would otherwise share one bucket and 429. Every scenario warms up first (20 unmeasured list reads, 10 for the
index experiment); list scenarios run 200 iterations, saves 100.

What the numbers include on the write path: naming allocation
(`CUST-.#####`), entity hooks, the audit hook's row and the
outbox insert — measured as the client sees them (POST/PATCH round trip
through the ASGI app).

## Environment

- Machine: Apple Silicon (arm64, 10 cores), 32 GB RAM.
- Postgres 17.6 in the shared local Docker stack (same instance the test
  suites use — other agents' tests ran concurrently, so single-sample
  outliers are I/O noise; both full runs are reported below).
- `shared_buffers = 128MB`, `max_connections = 100`,
  `effective_cache_size = 128MB` (untuned Docker defaults).
- Engine pool min 1 / max 10, naming pool min 1 / max 4
  (`packages/erp-core/src/erp_core/db.py`).

Caveats: Docker Desktop file I/O on macOS is much slower than production
block storage, and `shared_buffers` is tiny next to the 1M-row table, so
cold-cache reads dominate the slow queries. Treat absolute numbers as a
floor for tuned hardware, and the plans as the portable finding.

## Seed data

`erp-bench seed` (deterministic, seed 42) creates 5 tenants with uneven
sizes and bulk-loads 1,000,000 `crm.Customer` rows with `COPY` in 50k
batches — about one minute. The distribution is uneven like real data: 1% of the
customers are dormant, unchanged for longer than all others. They are the only
`Inactive` ones and have one owner. Of the rest 99% are Active and 1% Lead. (Runs
A to F had Active/Lead/Inactive at 50/30/20, spread evenly over time, so they
don't show what a filter for old documents costs.) ~40% of rows carry a tenant custom
field (`custom.tier` gold/silver/bronze at 20/30/50), names follow the
`CUST-.#####` naming series, emails are unique per tenant, timestamps
spread over two years. `bench-01` (the measured tenant) also gets the
`tier` custom-field customization.

| Tenant   | Rows    | Share |
| -------- | ------- | ----- |
| bench-01 | 400,000 | 40%   |
| bench-02 | 250,000 | 25%   |
| bench-03 | 150,000 | 15%   |
| bench-04 | 120,000 | 12%   |
| bench-05 | 80,000  | 8%    |

Bulk rows go straight to `crm.customer` with `COPY`: past the write
layer, so they leave no audit rows (the audit is a write hook) and no outbox rows (both are
per-request side effects of the write path, measured separately by the
save benchmark). After the load the naming counters are advanced past the
seeded names so API creates never collide, and the table is
`VACUUM ANALYZE`d. `erp-bench seed --cleanup` removes everything the seed
created (idempotent).

## List results (ms, 400k-row tenant)

**Current numbers: runs E and F** (26 December 2026, issue #481). Same data,
same machine, one after the other: E with the engine before that change, F with
it. The machine was shared with other work (load 9 to 28 on 10 cores).

| Scenario                                      | E p50 | E p95 | F p50 | F p95 |
| --------------------------------------------- | ----- | ----- | ----- | ----- |
| First page, default sort (`modified_at` desc) | 84.7  | 107.4 | 10.8  | 16.3  |
| First page, sort by `customer_name`           | 14.8  | 33.6  | 10.6  | 13.6  |
| First page, sort by `email`                   | 13.7  | 25.7  | 11.2  | 18.4  |
| First page, sort by `status`                  | 14.4  | 27.9  | 11.0  | 15.1  |
| Filter `status = Active`                      | 89.6  | 138.4 | 11.5  | 14.3  |
| Filter `customer_name like 'son'`             | 10.9  | 23.5  | 10.4  | 13.6  |
| Filter custom field `tier = gold`             | 45.8  | 58.1  | 10.9  | 13.9  |
| Deep page (100th page × 100 rows)             | 80.2  | 86.8  | 12.3  | 16.3  |

Until then the default sort did not use its index: the engine asked for
`modified_at DESC NULLS LAST`, which Postgres does not recognise in a `DESC`
index ([ADR 0006](../adr/0006-index-management.md), decision 6). Every list in
the default sort read and sorted all the tenant's rows. This page said
otherwise, because the tool explained a hand-written copy of the query without
`NULLS LAST`. It now records the query the engine sends and explains that one.

### Pages read

Times depend on what else the machine does; the number of 8 kB pages a query
reads does not. `erp-bench bench` therefore counts them for ten lists and ends
with exit code 1 if one reads more than 100. Five have no filter or one value:
no filter, the frequent status, the status of the new 1%, the status of the
dormant 1% and their owner. With the list indexes
([ADR 0006](../adr/0006-index-management.md), decision 7) each reads 24 or fewer.
Three are read in parts (decision 8): several statuses, all but some statuses,
and own documents or shared ones. The last two have another condition besides:
all but one status, of one owner; and own or shared, all but one status. These
must not be read a status at a time. The five read at most 44. A list that walks through
its tenant's rows reads thousands. `tools/bench/tests/test_pages_read.py` checks
the same with 50,000 customers in CI, also that the check fails without the
indexes or without the parts.

### Earlier runs

Two full runs (A, B) on different days against the shared instance, a
third run (C) with two back-to-back repeats (r0, r1) to characterize
variance, and a fourth run (D) after the issue-#173 index management
landed (default access-path indexes plus per-field `(tenant_id, column,
id)` indexes for every `in_list_view`/`search_field` column):

| Scenario                                      | Run  | p50   | p95   | p99   | max   |
| --------------------------------------------- | ---- | ----- | ----- | ----- | ----- |
| First page, default sort (`modified_at` desc) | A    | 77.4  | 94.3  | 112.4 | 134.2 |
| First page, default sort                      | B    | 79.8  | 105.7 | 125.2 | 140.7 |
| First page, sort by `customer_name`           | A    | 89.5  | 111.6 | 120.2 | 135.2 |
| First page, sort by `customer_name`           | B    | 107.5 | 265.0 | 343.5 | 626.0 |
| Filter `status = Active`                      | A    | 73.6  | 94.8  | 102.8 | 142.0 |
| Filter `status = Active`                      | B    | 76.0  | 108.1 | 139.4 | 222.4 |
| Filter `customer_name like 'son'`             | A    | 50.7  | 62.0  | 72.4  | 84.6  |
| Filter `customer_name like 'son'`             | B    | 56.8  | 84.7  | 150.5 | 183.4 |
| Filter custom field `tier = gold`             | A    | 56.7  | 73.1  | 94.0  | 138.5 |
| Filter custom field `tier = gold`             | B    | 56.4  | 68.0  | 74.6  | 95.8  |
| Deep page (100th page × 100 rows)             | A    | 75.5  | 87.8  | 90.4  | 91.1  |
| Deep page                                     | B    | 69.4  | 79.9  | 81.8  | 82.3  |
| First page, default sort                      | C r0 | 79.4  | 109.1 | 160.9 | 196.6 |
| First page, default sort                      | C r1 | 78.6  | 107.4 | 153.5 | 203.0 |
| First page, sort by `customer_name`           | C r0 | 90.6  | 128.1 | 180.0 | 192.7 |
| First page, sort by `customer_name`           | C r1 | 91.3  | 112.1 | 132.7 | 212.7 |
| Filter `status = Active`                      | C r0 | 74.5  | 189.9 | 306.2 | 354.0 |
| Filter `status = Active`                      | C r1 | 68.5  | 77.9  | 84.8  | 184.9 |
| Filter `customer_name like 'son'`             | C r0 | 54.6  | 209.9 | 290.8 | 315.4 |
| Filter `customer_name like 'son'`             | C r1 | 48.2  | 59.1  | 65.2  | 66.7  |
| Filter custom field `tier = gold`             | C r0 | 56.1  | 323.0 | 488.3 | 541.5 |
| Filter custom field `tier = gold`             | C r1 | 50.6  | 62.4  | 67.2  | 137.7 |
| Deep page (100th page × 100 rows)             | C r0 | 69.0  | 72.4  | 74.9  | 75.5  |
| Deep page                                     | C r1 | 68.8  | 78.9  | 80.1  | 80.5  |
| First page, default sort                      | D    | 89.5  | 108.8 | 134.4 | 152.0 |
| First page, sort by `customer_name`           | D    | 9.2   | 12.0  | 13.9  | 18.0  |
| First page, sort by `email` (new index)       | D    | 9.6   | 19.3  | 32.9  | 34.3  |
| First page, sort by `status` (new index)      | D    | 7.0   | 12.6  | 28.9  | 54.7  |
| Filter `status = Active`                      | D    | 75.2  | 102.3 | 117.8 | 126.7 |
| Filter `customer_name like 'son'`             | D    | 55.4  | 82.5  | 113.0 | 656.3 |
| Filter custom field `tier = gold`             | D    | 57.6  | 71.5  | 76.9  | 90.9  |
| Deep page (100th page × 100 rows)             | D    | 82.1  | 91.3  | 98.4  | 100.1 |

The deep page costs the same as the first page (cursor-based, no OFFSET); in
runs A to D both sorted all the tenant's rows.

Run D is the before/after for issue #173: every `in_list_view` sort now
rides its own `(tenant_id, column, id)` index (`customer_name` p95 112–265
ms across runs A–C → 12.0 ms; new `email`/`status` scenarios peak at 19.3
and 12.6 ms). The default sort and the filters stayed at 75–90 ms because
they did not use their index yet (see runs E and F). The `like` max (656 ms)
is a single cold-cache sample; its p95 is 82.5 ms.

## Save results (ms)

| Scenario                                 | Run  | p50  | p95   | p99   | max   |
| ---------------------------------------- | ---- | ---- | ----- | ----- | ----- |
| Create (naming + hooks + audit + outbox) | A    | 21.7 | 37.9  | 50.8  | 63.7  |
| Create                                   | B    | 17.4 | 59.1  | 84.3  | 116.0 |
| Update incl. version-checked PATCH       | A    | 14.5 | 22.1  | 27.0  | 60.6  |
| Update                                   | B    | 24.8 | 107.1 | 183.3 | 192.5 |
| Create                                   | C r0 | 12.1 | 21.6  | 25.4  | 75.0  |
| Create                                   | C r1 | 13.5 | 28.0  | 31.6  | 36.7  |
| Update                                   | C r0 | 14.5 | 19.3  | 24.4  | 32.7  |
| Update                                   | C r1 | 12.4 | 16.3  | 17.8  | 21.6  |

Both well under the 300 ms target; the write path is dominated by one
short transaction (naming upsert on its own small pool, single-row
insert/update, trigger + outbox in the same commit).

## Concurrency (first-page readers)

Runs E and F (issue #481) show what the unused index cost: 27 against 151
requests per second with 32 clients.

| Clients | Run | p50 (ms) | p95 (ms) | Throughput (rps) |
| ------- | --- | -------- | -------- | ---------------- |
| 1       | A   | 76.0     | 100.2    | 12.5             |
| 1       | B   | 98.4     | 163.0    | 9.5              |
| 8       | A   | 185.9    | 334.9    | 36.7             |
| 8       | B   | 364.1    | 633.9    | 20.0             |
| 32      | A   | 934.2    | 1256.3   | 33.0             |
| 32      | B   | 1272.1   | 1648.1   | 24.5             |
| 1       | C   | 80.3     | 95.4     | 12.3             |
| 8       | C   | 199.0    | 380.0    | 34.5             |
| 32      | C   | 932.9    | 1209.1   | 33.1             |
| 1       | E   | 80.8     | 92.1     | 12.2             |
| 8       | E   | 305.2    | 474.3    | 24.8             |
| 32      | E   | 1146.4   | 1520.8   | 27.3             |
| 1       | F   | 10.3     | 11.5     | 96.8             |
| 8       | F   | 43.8     | 77.9     | 163.0            |
| 32      | F   | 150.4    | 643.9    | 150.7            |

Throughput stops growing past 8 clients. In runs A to E that was mostly
Postgres sorting; in run F it is the in-process app, which shares one event
loop, and the engine pool of 10 connections. A production verdict on
concurrent throughput needs the API as a real server (uvicorn workers)
against an isolated database.

## Slowest query plan

Before issue #173, the name-sort page was the slowest list query. Its plan
(run B) showed why — a parallel sequential scan of all 1M rows plus a
top-N sort, because there was no composite index on `(tenant_id,
customer_name)`:

```text
Limit  (cost=39410.25..39412.70 rows=21 width=264) (actual time=82.519..85.647 rows=21 loops=1)
  Buffers: shared hit=11119 read=17705
  ->  Gather Merge  (cost=39410.25..78062.05 rows=331278 width=264) (actual time=82.517..85.644 rows=21 loops=1)
        ->  Sort  (cost=38410.22..38824.32 rows=165639 width=264) (actual time=79.009..79.010 rows=17 loops=3)
              Sort Key: customer_name, id
              Sort Method: top-N heapsort  Memory: 34kB
              ->  Parallel Seq Scan on customer  (cost=0.00..33944.33 rows=165639 width=264) (actual time=2.188..43.492 rows=133367 loops=3)
                    Filter: ((deleted_at IS NULL) AND (tenant_id = 'e32618f3-…'::uuid))
                    Rows Removed by Filter: 200000
Execution Time: 85.697 ms
```

17k blocks (~138 MB) read per execution on cold cache: the table does not
fit in 128 MB `shared_buffers` on this host. The plan is I/O-bound, which
is why run B's p95 (265 ms) diverges from run A's (112 ms) while the
medians agree — shared-instance I/O stalls, not plan shape.

After issue #173 the name sort rides `ix_customer_tenant_id_customer_name`
(run D p95 12.0 ms). Since issue #481 the default sort reads
`ix_customer_tenant_id_modified` as well (run F):

```text
Limit  (cost=0.42..6.37 rows=21 width=393) (actual time=0.039..0.051 rows=21 loops=1)
  Buffers: shared hit=4
  ->  Index Scan using ix_customer_tenant_id_modified on customer
        (cost=0.42..111632.75 rows=394400 width=393)
        (actual time=0.037..0.047 rows=21 loops=1)
        Index Cond: (tenant_id = 'e32618f3-…'::uuid)
        Filter: (deleted_at IS NULL)
Planning Time: 0.185 ms
Execution Time: 0.077 ms
```

What remains of the 11 ms per request is Python, pooling and HTTP on this
host. Lists that still sort all the tenant's rows are named in ADR 0006,
decision 6.

## Index experiment: per-tenant partial expression index

> The plans in this section come from the hand-written copy of the query (see
> runs E and F): in October 2026 the engine's own query did not walk the
> default-sort index. With #481 it does. ADR 0006, decision 6, has the
> measurements for the engine's query.

`erp-bench index-experiment` measures the `tier = gold` filter on
`bench-01` in three arms — baseline, extended statistics only, and the
real `ensure_custom_field_index` mechanism (then the SQL function
`core.ensure_custom_field_index`, now `erp_core.metadata.indexes` since
issue #362; ADR 0006: partial
(`tenant_id`, expression) index named `customer_cf_tier_<tenant8>` plus a
shared extended-statistics object, `ANALYZE` after creation) — then drops
everything again. The run upgrades the seed's `tier` customization with
`in_filter: true` in place because the real function only indexes flagged
fields, and restores it afterwards.

|                     | p50     | p95     | Plan                                                     |
| ------------------- | ------- | ------- | -------------------------------------------------------- |
| Before (run D)      | 63.1 ms | 81.2 ms | Modified-sort index scan, rows est 2008 vs 32073 actual  |
| Stats only          | 60.2 ms | 85.5 ms | Same plan, rows est 30940 vs 32073 actual                |
| After (+ `ANALYZE`) | 41.2 ms | 85.5 ms | Same plan; partial index created and picked where useful |

The extended statistics fix the estimate miss outright (2,008 → 30,940
estimated vs 32,073 actual) — that half of the ticket's question is
settled: keep the statistics, no query rewrite. (Since #474 only text fields
such as `tier` share them, other types have an object per tenant; see
[ADR 0006](../adr/0006-index-management.md).) The partial index does
not change this query's plan: with `ORDER BY modified_at DESC LIMIT 21`
the default-sort index already avoids the sort, so the planner correctly
keeps it. The index is picked where the shape benefits — a selective
count over the same predicate uses a Bitmap Index Scan on
`customer_cf_tier_e32618f3`. Wall-clock stays I/O-bound on cold Docker
storage either way (the #14 caveat stands: no p95 gain on this host), and
`bench-01` holds 40% of the table, the worst case for a per-tenant index.
The index is dropped after the run; the statistics object goes with its
last index.

## Verdict against §24

- **List p95 \< 200 ms at 1M rows: met.** Since issue #481 every scenario
  of the bench tool stays under 20 ms (run F). The scenarios leave out the slow
  case: a filter whose matches are all long-unchanged documents took about
  90 ms with 150,000 rows and about 500 ms with 600,000
  ([ADR 0006, decision 6](../adr/0006-index-management.md)). Before, it was met
  on typical runs, with transient misses under shared-instance load: runs A and
  C-r1 pass every
  scenario (worst p95 128.1 ms); run B misses only the unindexed name
  sort (p95 265 ms, max 626 ms), and run C-r0 catches a mid-run I/O
  storm that hits several scenarios at once (custom-filter p95 323 ms,
  max 541 ms) while C-r1, minutes later on the same data, peaks at
  112.1 ms. Medians never move (48–91 ms across all runs), which points
  at shared-host I/O stalls.
- **Save p95 \< 300 ms: met with wide headroom.** Worst measured p95 is
  107.1 ms (run B update, storm-affected); the other four
  run-halves peak at 16–59 ms.
- **Issue #173 acceptance (any `in_list_view` sort under 200 ms p95 at
  1M rows): met.** Run D sorts by `customer_name`, `email` and `status`
  peak at 12.0, 19.3 and 12.6 ms p95. Every list scenario in run D stays
  under 200 ms p95 (worst: 108.8 ms default sort); the single 656 ms
  `like` sample is a cold-cache max, p95 82.5 ms.

## How to rerun

Never against the shared `postgres` database. Use a scratch database in
the same instance, then drop it:

```bash
psql "postgresql://postgres:postgres@127.0.0.1:55433/postgres" \
  -c "CREATE DATABASE erp_bench"
# The platform migrations create everything on the fresh database (and the
# identity database `erp_bench_identity` next to it); the bench app uses a
# stubbed request context (never the auth sidecar) and seeds its kernel user
# straight into core."user", with no identity user.
export DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:55433/erp_bench
uv run erp db migrate
uv run erp modules install --all
uv run erp-bench seed                      # ~1M rows, a minute or two
uv run erp-bench bench --out my-run.json   # scenarios + slowest plan
uv run erp-bench index-experiment          # before/after, index dropped
uv run erp-bench seed --cleanup            # remove bench tenants + rows
psql "postgresql://postgres:postgres@127.0.0.1:55433/postgres" \
  -c "DROP DATABASE erp_bench WITH (FORCE)" \
  -c "DROP DATABASE erp_bench_identity WITH (FORCE)"
```

The benchmark never runs in CI (minutes, needs ~1M rows); only its pure
unit tests (`tools/bench/tests`) run there via the `bench` scope in
`tools/ci/scopes.toml`.
