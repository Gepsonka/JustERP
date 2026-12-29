---
title: Query reports
sidebar_position: 7
---

Module developers ship parameterized SQL reports in
`modules/<name>/metadata/reports/*.yaml`. Tenants never write SQL:
the builder is their tool. Query reports execute in the request
transaction on the tenant-scoped connection exactly like every other
query (the database does not filter by tenant; the SQL must), with
parameters as bound values only — and with the caller's record rules
wrapped around every row.

## The YAML shape

```yaml
name: runs_by_status
title: Report runs by status
entity: reporting.ReportRun
scope: rows
record_id_column: id
reads: [reporting.ReportRun]
description: Finished report runs by status for this tenant.
parameters: []
columns: [id, status, format, total_rows]
# Roles that may run this report. Query reports do NOT apply field
# permission levels (see below), so this list is the access gate.
# It defaults to Tenant Admin only when omitted.
allowed_roles: [Tenant Admin]
sql: |
  SELECT id, status, format, total_rows FROM reporting.report_run
  WHERE tenant_id = :tenant_id AND deleted_at IS NULL
  ORDER BY status, created_at DESC
```

(The module ships exactly this report as `reporting.runs_by_status`:
it reads only its own run table, so it needs no dependency.)

- `entity` is the entity the rows belong to (`Module.Entity`).
- `name` must equal the file name, `reads` must be non-empty and
  include `entity`, and (rows scope) `columns` must include
  `record_id_column`. Only `SELECT`/`UNION` roots pass —
  `INTERSECT`, `EXCEPT`, `VALUES` and parenthesized roots are
  rejected, as are references to the `meta`, `core`, `audit`, `auth`,
  `information_schema`, `pg_catalog` and `pg_toast` schemas in any
  quoting or case.
- `allowed_roles` lists the roles that may run the report
  (default: Tenant Admin only). A caller outside the list reads the
  report as not found — the same 404 a hidden saved report reads.
- `scope: rows` (the default) needs `record_id_column`: the result
  column holding the entity's document id. The engine filters your rows by
  the caller's record rules on the entity, so rows the caller cannot read
  never appear.
- `scope: aggregate` is for pure aggregates over several entities (no
  document ids). It declares every entity in `reads`, requires read
  permission on each, and is refused for any caller who may not see
  every document of _any_ of them: a record rule, an owner-only grant or
  a User Permission is enough. For a child type the documents of its
  parents count.
- Parameters are type-checked (`400` on mismatch, including NUL
  bytes in strings and integers outside the bigint range) and bound
  positionally with an explicit cast — never interpolated.
  `:tenant_id` is always engine-provided; every other `:name` must be
  declared, and the SQL must actually filter on the `:tenant_id`
  predicate (selecting a column merely named `tenant_id` is refused).
- Days are those of the person who runs the report: `current_date`,
  `created_at::date` and `date_trunc('month', created_at)` use their time zone,
  and a `datetime` parameter without an offset is a time of theirs. Do not
  convert with `AT TIME ZONE` yourself.

## The order of the rows

End your SQL with an `ORDER BY`. It decides the order on the screen and in an
export, and which rows are kept when the report has more than the row cap.

Your SQL can't end in `LIMIT`, `OFFSET` or `FETCH`: the report is refused when
it loads. Use them in a subquery and order outside it:

```sql
SELECT id, grand_total FROM (
  SELECT id, grand_total FROM sales.sales_order
  WHERE tenant_id = :tenant_id AND deleted_at IS NULL
  ORDER BY grand_total DESC, id LIMIT 10
) top
ORDER BY grand_total DESC
```

Rows that your `ORDER BY` leaves equal are sorted by the result columns, from
the first to the last. Without an `ORDER BY` all rows are sorted this way. So
the same data gives the same order every time.

- Columns of a type without a sort order are skipped, such as `json`, `xml`,
  `point` or `box`, and columns that hold a whole row. Rows that differ only
  there may swap places. Use `jsonb` in place of `json` to avoid this.
- `json_agg`, `array_agg` and `string_agg` have their own order inside one
  value. Write it in the call, as in `string_agg(name, ', ' ORDER BY name)`.
- `DISTINCT ON` needs an `ORDER BY`.

Sorting has a price on large reports. An index that starts with the columns
you filter by, followed by the columns you order by, keeps the first page fast.

## Field levels are not applied — roles are

Builder reports reuse the list path, so hidden fields stay hidden.
Query reports cannot do that: they return whatever columns their SQL
selects. **You, the author, are responsible for what `columns`
reveals.** Keep query reports to columns every listed role may read,
or split the report per audience. Record rules _do_ apply (rows the
caller cannot read never appear); field permission levels do _not_.
The `allowed_roles` gate plus the read grant on the entity are the
whole access control — when in doubt, list fewer roles.

## Never add up two currencies

A report of the builder splits amounts by currency; your SQL has to do it itself.
When you use `SUM`, `AVG`, `MIN` or `MAX` on an amount, select its currency as a
column and group by it:

```sql
SELECT status, currency_code, SUM(grand_total) AS total
FROM sales.sales_order
WHERE tenant_id = :tenant_id AND deleted_at IS NULL
GROUP BY status, currency_code
```

Don't convert with today's rate. Use an amount that the document stores in the
company's currency. For the modules in this repository a test
(`modules/reporting/tests/test_shipped_amounts.py`) refuses a sum without its currency.

## The registration gate

Reports are validated when they load — a hostile report fails the
install, never a run. Validation lexes the SQL quote-aware (dollar
quoting, `E`/`U&` strings, nested comments and exotic whitespace are
rejected outright), then checks the `sqlglot` AST (Postgres dialect):

- exactly one `SELECT`/`UNION` statement (anything sqlglot cannot
  parse is rejected, never accepted),
- no DML/DDL/transaction/locking nodes anywhere, including
  data-modifying CTEs (`FOR UPDATE`, `SELECT INTO`, stacked statements),
- every function call allowlisted by its final identifier — quoted
  (`"pg_sleep"(1)`), case-folded (`PG_SLEEP`), schema-qualified
  (`pg_catalog.pg_sleep`) and table-function spellings
  (`generate_series`/`unnest` in `FROM`, `LATERAL`) all resolve to the
  same call and are rejected unless listed,
- every table reference resolves to a declared entity's real table
  (from the entities' definitions) or a same-statement CTE; the `meta`,
  `core`, `audit` and `auth` schemas are refused in any quoting or
  case,
- placeholders are rewritten from the token stream, so a `:name`
  inside a string literal or a comment stays text and never binds,
- the SQL must provably scope every table to the request tenant: each
  table is anchored by `<alias>.tenant_id = :tenant_id` or joined on
  `tenant_id` to an anchored table (the engine's tenant SQL analysis;
  selecting a column merely named `tenant_id` proves nothing), and a
  tenant predicate bound to any other parameter is refused,
- every selected column is checked against the AST: a declared
  `record_id_column` or `columns` entry the SQL never produces is
  rejected at registration instead of failing at run time.

## Bounds and extension points

Runs carry a 10-second statement timeout, a 5000-row cap, and a
read-only transaction. Interactive runs answer inline within those
caps; every export (CSV, XLSX) becomes a worker job, and needs the
`export` right on every record type the report `reads`. PDF export is
rejected at enqueue in this slice — the printing feature renders
documents, not report tables, so wiring it is a follow-up. Results
are not cached across callers: a correct cache key must fold in
tenant, user, roles and the record-rule digest — when in doubt, do
not cache. Result links stop working after the 7-day expiry; rows
themselves are kept until a maintenance job deletes them. Heavy
reports belong on a read replica (a `reporting.read_replica_url`
setting, documented but not wired); expensive repeating aggregates
belong in a materialized view refreshed by a scheduled worker job (a documented
follow-up).

## Testing a report

Mirror the module's own suites (`modules/reporting/tests/`):

1. Validation battery: each hostile shape above is rejected.
2. Wrapper proof: with a record rule on the entity, a second role sees
   only its rows — through the HTTP run endpoint, not just the service.
3. Injection proof: a parameter like `Active' OR '1'='1` matches
   nothing (bound value, never SQL).
4. Isolation proof: another tenant's rows never appear; aggregate
   reports refuse callers with hidden documents with `403`.
