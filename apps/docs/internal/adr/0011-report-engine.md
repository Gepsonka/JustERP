# ADR-0011: report engine on Postgres and read replicas

- Date: 2026-12-01
- Status: accepted
- Deciders: maintainer
- Supersedes: none
- Superseded by: none

## Context

[§18](/root/ARCHITECTURE#18-reporting) defines four report types (report
builder, query reports, script reports, dashboards), all executed against the
tenant's own Postgres data with tenant scoping and record rules applied.

> Update (#343, Dec 2026): tenant isolation no longer uses Postgres row-level
> security. The engine scopes every statement with `tenant_id`, proven by
> `erp_core.data.tenant_sql.analyze`; reports run through the same guarded
> `TenantConnection`.

[§24](/root/ARCHITECTURE#24-performance-and-scaling) names a read replica for
reports and exports and materialized views for aggregates, and
[§27](/root/ARCHITECTURE#27-decisions) listed "query builder only vs add
an OLAP store later" as open (issue #76). There is no real report load yet, so
choosing an OLAP store now would be a guess, and a second store would have to
be operated, synchronised and permission-checked on every deployment, against
the easy self-hosting goal of §9.15.

## Decision

Reports run on **Postgres, on a read replica when one is configured**, using
the query builder, materialized views refreshed by pg_cron, and jobs for long
runs and exports, exactly as §18 and §24 describe. No OLAP store is built now.

The decision is revisited with real load data. An OLAP store (a column store
fed from Postgres) is considered when, after indexes and materialized views
have been applied, **any** of these holds. The values are an initial,
labelled proposal and may be changed by a later ADR once measurements exist:

1. The p95 run time of interactive reports (those not run as jobs) exceeds
   **10 seconds** for **two consecutive weeks** on the supported hardware
   profile.
2. Report load keeps replica lag above **30 seconds** at p95 for a week, or
   the replica's CPU above **70 percent** during business hours for a week,
   after the heaviest reports were moved to materialized views.
3. A single tenant's largest reporting fact entity (for example
   stock ledger rows or journal lines) exceeds **100 million** rows.

Below these thresholds the answer to a slow report is an index, a
materialized view, a job, or a bigger replica, not a new store.

## Alternatives considered

- **Add an OLAP store now (ClickHouse, DuckDB service):** rejected for now.
  Needs ETL, a second permission and tenant-isolation model and a second thing
  to back up and run, for a load that does not exist yet.
- **Query builder on the primary only:** rejected. Reports would compete with
  transactional work. The replica is optional, so a deployment without one
  still works, only slower under load.
- **Decide the threshold later:** rejected. Without a named trigger the
  decision is never revisited. The ticket asked for the threshold.

## Consequences

- The report runner must record the data the thresholds need (run time, job
  versus interactive, rows scanned) per report, and the platform must expose
  replica lag, so the triggers can be evaluated. Until it does, nothing can
  trigger the change.
- The report builder keeps compiling to the query builder rather than to
  hand-written SQL, so a later second store has one place to plug in. Query
  reports are plain SQL and would need porting then.
- Without a replica, reports run on the primary. Heavy ones should be jobs
  (§18).

## Open questions

- Which OLAP store, if any, and how it would be fed. Not decided here.
- Whether the thresholds hold up against measured load (see Decision).
