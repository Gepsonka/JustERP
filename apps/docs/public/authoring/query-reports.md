---
title: Query reports
sidebar_position: 7
---

Module developers ship parameterized SQL reports in
`modules/<name>/metadata/reports/*.yaml`. Tenants never write SQL:
the builder is their tool. Query reports execute in the request
transaction with the tenant context and RLS exactly like every other
query, with parameters as bound values only — and with the caller's
record rules wrapped around every row.

## The YAML shape

```yaml
name: widgets_by_status
title: Widgets by status
entity: t99.Widget
scope: rows
record_id_column: id
reads: [t99.Widget]
description: Open widgets grouped by status.
parameters:
  - name: status
    type: text # text | int | decimal | boolean | date | datetime | uuid
    required: false
    default: null
columns: [id, widget_name, status]
sql: |
  SELECT id, widget_name, status FROM t99.widget
  WHERE tenant_id = :tenant_id AND (:status IS NULL OR status = :status)
```

- `entity` is the entity the rows belong to (`Module.Entity`).
- `scope: rows` (the default) needs `record_id_column`: the result
  column holding the entity's document id. The engine runs
  `SELECT ... FROM (<your sql>) r WHERE r.<id> IN (SELECT id FROM
<entity table> WHERE <the caller's record-rule predicate>)`, so rows
  the caller cannot read never appear.
- `scope: aggregate` is for pure aggregates over several entities (no
  document ids). It declares every entity in `reads`, requires read
  permission on each, and is refused for any caller who has a record
  rule on _any_ of them.
- Parameters are type-checked (`400` on mismatch) and bound positionally
  with an explicit cast — never interpolated. `:tenant_id` is always
  engine-provided; every other `:name` must be declared.

## The registration gate

Reports are validated when they load — a hostile report fails the
install, never a run:

- a single `SELECT`/`WITH` statement (no `;` stacking),
- no write/DDL/transaction verbs, no `FOR UPDATE`/`FOR SHARE`,
- no calls outside the function allowlist (`pg_sleep`, `set_config`,
  `dblink`, `generate_series` and custom functions are rejected),
- no references to the `meta`, `core`, `audit` or `auth` schemas,
- rows must be scoped by `tenant_id` (RLS stays the safety net).

A report that touches an undeclared table cannot be detected
statically, so keep `reads:` honest and write the adversarial test
below.

## Bounds and extension points

Runs carry a 10-second statement timeout, a 5000-row cap, and a
read-only transaction. Table runs above the inline threshold and every
export become worker jobs (CSV/XLSX always; PDF through the printing
feature when it is enabled). Results are not cached across callers in
this slice: a correct cache key must fold in tenant, user, roles and
the record-rule digest (see `cache_key_for` in the module) — when in
doubt, do not cache. Heavy reports belong on a read replica
(`reporting.read_replica_url`, documented but not wired); expensive
repeating aggregates belong in a materialized view refreshed by pg_cron
(a documented follow-up).

## Testing a report

Mirror the module's own suites (`modules/reporting/tests/`):

1. Validation battery: each hostile shape above is rejected.
2. Wrapper proof: with a record rule on the entity, a second role sees
   only its rows — through the HTTP run endpoint, not just the service.
3. Injection proof: a parameter like `Active' OR '1'='1` matches
   nothing (bound value, never SQL).
4. Isolation proof: another tenant's rows never appear; aggregate
   reports refuse record-ruled callers with `403`.
