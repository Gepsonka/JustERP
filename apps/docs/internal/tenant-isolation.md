---
title: "Tenant isolation"
---

# Tenant isolation in the engine (`ARCHITECTURE.md` §6.4)

Postgres has **no row-level security and no policies**. The engine isolates
tenants: every statement on a tenant table carries
`tenant_id = <request tenant>` as a bound parameter, and two guards prove it.
The database keeps integrity: composite `(tenant_id, x)` foreign keys and a
unique `(tenant_id, id)` index on every entity table make a cross-tenant
reference impossible even when application code is wrong. The kernel
references without a composite key (a grant's role, a bundle's role and
profile, a profile assignment, a document share's users) are checked by
kernel write hooks on every write (`erp_core.kernel.access_guards`,
issue #360).

## The data layer (`erp_core.data`)

The kernel package `packages/erp-core/src/erp_core/data/` is the one way
kernel and module code reach tenant rows.

- **`TenantConnection`** is what `tx.connection` is in every request and job
  transaction. It wraps a connection of the one application role
  (`DATABASE_URL`), runs as the engine component, carries `tenant_id`
  and keeps the asyncpg API (`fetch`, `fetchrow`, `fetchval`, `execute`,
  `executemany`, `cursor`, `transaction`, …). Raw SQL binds
  `tx.connection.tenant_id`:

  ```python
  await tx.connection.fetch(
      "SELECT id FROM sales.sales_order WHERE tenant_id = $1 AND status = $2",
      tx.connection.tenant_id,
      "open",
  )
  ```

  `TenantConnection.unscoped` returns the raw connection for the few kernel
  paths that run statements the analysis cannot prove (DDL, catalogue reads
  with dynamic names). Module code never uses it.

- **`EntityStore`** (metadata entities) and **`TableStore`** (plain module
  tables) build scoped queries: every query adds `tenant_id = $1` and,
  where the table has it, `deleted_at IS NULL`. Use them before writing raw
  SQL.

- **`analyze()`** (`tenant_sql.py`, built on sqlglot) proves that each
  tenant-table reference in a statement is anchored:
  - `alias.tenant_id = $n` in the `WHERE` or `JOIN … ON` of the same query
    block (a top-level `AND` conjunct; an `OR` anchors only if every branch
    does);
  - `alias.tenant_id = other.tenant_id` where `other` is anchored (also
    across a correlated subquery), or `JOIN … USING (tenant_id)`;
  - an `INSERT` whose `tenant_id` column comes from `$n` (or from an
    anchored source in `INSERT … SELECT`);
  - `core."user"` only by `id = $n` or joined to an anchored membership
    table; `core.tenant` is keyed by `id`.

  Every relation not in `GLOBAL_TABLES` is a tenant table, so an unknown or
  dynamic table name fails closed. `GLOBAL_TABLES` lists the relations
  without tenant data; `packages/erp-core/tests/test_tenant_sql.py` keeps it
  in sync with the catalogue, so a new global table must be added there.

## Custom field values

Read a custom field that is not text through `erp_core.custom_values`
(`custom_value` for a SQLAlchemy expression, `custom_value_sql` for text). It
reads the value inside `CASE WHEN tenant_id = $n THEN … END`, so it never meets
another tenant's value, and with `JSON_VALUE`, so a value that does not fit the
type is NULL and no error (`fitting_values` does the same for a row that was
read): the same field can be a number for one tenant and
a text for another, and a `tenant_id` condition beside a cast does not keep
Postgres from evaluating it for the other tenant's row (issue #474,
[ADR 0006](./adr/0006-index-management.md)). `analyze()` finds the usual casts
made any other way: `::` and `CAST` of `custom ->> 'x'`, `custom['x']` or a JSON
function, and `jsonb_to_record`. It does not see a cast by a function such as
`to_number`, or one outside the subquery that read the value.

## SQL functions

A function call is checked wherever it appears (select list, `FROM`,
`LATERAL`, `WHERE`):

- A function that reads one tenant's rows takes the tenant id as an
  argument, which must be a bound `$n` (the runtime guard checks it), and
  is called schema-qualified. Kernel ones are listed in `TENANT_FUNCTIONS`;
  a module declares its own once, at import time of the code that calls it:

  ```python
  from erp_core.data import register_tenant_function

  register_tenant_function("quality.inspector_email", tenant_arg=0)
  ```

  The CI guard reads the same calls from the module source, so the
  declaration covers both guards.

- Kernel functions that read or write no tenant rows (identity lookups,
  owner-only DDL helpers, platform metadata) are listed in
  `GLOBAL_FUNCTIONS`; functions in `GLOBAL_SCHEMAS` (`queue`, `pg_catalog`,
  ...) are allowed too.
- Any other schema-qualified function is refused, and so are functions that
  run SQL from a string (`query_to_xml`, `table_to_xml`, `dblink`, ...).

## Runtime guard

The `TenantConnection` checks every statement before it reaches Postgres
(`fetch`, `fetchrow`, `fetchval`, `execute`, `executemany`, `fetchmany`,
`cursor`, and every run of a `prepare()`d statement). A statement fails when:

- `analyze()` cannot prove the statement anchored, or
- a tenant predicate is bound to a value other than the connection's tenant.

`ERP_TENANT_SQL_GUARD` decides what a failure does:

| Mode      | Where                                                                                          | Effect                                                                                                                                                                                           |
| --------- | ---------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `log`     | default (production, development, everything outside tests)                                    | logs a `tenant_sql_guard` warning on the `erp_core.tenant_sql_guard` logger with the statement fingerprint, the reason and the statement text (never a parameter value), then runs the statement |
| `enforce` | every pytest run (the `erp_core.pytest_plugin` plugin, a `pytest11` entry point of `erp-core`) | raises `TenantScopeError`; the statement does not run                                                                                                                                            |
| `off`     | explicit opt-out                                                                               | no check                                                                                                                                                                                         |

The analysis is cached per SQL text, so the check costs a dictionary lookup
on the hot path. `TenantScopeError` is a developer-facing error: it is not
mapped to an API error code and surfaces as a 500.

## CI guard

```bash
uv run python tools/ci/check_tenant_sql.py
```

`tools/ci/check_tenant_sql.py` runs `analyze()` statically on every SQL
literal (constants, concatenations and f-strings starting with
`SELECT`/`WITH`/`INSERT`/`UPDATE`/`DELETE`) in runtime Python: the kernel,
`apps/`, `modules/` and the CLI. f-string placeholders become opaque
names, so a dynamic table counts as a tenant table and a dynamic `WHERE`
proves nothing. It also fails module code that reaches around the tenant
connection (`get_pool()`, `pool.acquire()`, `asyncpg.connect()`,
`TenantConnection.unscoped`). A finding prints as
`path:line [Class.function] message`. `--list` prints every finding, allow-listed or not.

### Adding an allow-list entry

First try to make the statement provable: bind the tenant, join on
`tenant_id`, or move the query into `EntityStore`/`TableStore`. Only a
statement that is scoped but cannot be proven statically (SQL assembled at
runtime from scoped pieces, deliberate cross-tenant platform work such as
tenant creation or the worker's dispatcher, reads of global tables through
dynamic names) goes into `tools/ci/tenant_sql_allowlist.toml`:

```toml
[[allow]]
path = "modules/quality/src/erp_quality/service.py"
scope = "QualityService.summary"
reason = "Dynamic entity table; the clause list starts with tenant_id = $1 bound to tx.connection.tenant_id."
findings = 1
```

- `path` is repository-relative; `scope` is the `Class.function` the guard
  prints, without the brackets.
- `reason` says, as a full sentence, why every statement there is confined
  to one tenant. An entry whose reason is not a sentence fails.
- `findings` is how many findings the guard reports in that function. New
  SQL in an allow-listed function changes the count and fails the guard,
  so it is reviewed instead of riding on the old entry.
- An entry that no longer matches a finding fails too: remove it when the
  code changes.
- Allow-listed code still runs under the runtime guard in tests, so its
  tests must exercise those statements.

## Component access

Tenant isolation decides _which rows_ a statement reaches; component access
decides _which tables_. Every Python service connects with one role, so the
boundary between the parts of the backend is declared in
`packages/erp-core/src/erp_core/data/components.py` (`COMPONENT_ACCESS`),
the source of truth:

| Component  | Who                                                                                      | Reaches                                                                                                                  |
| ---------- | ---------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------ |
| `engine`   | every request and every worker job or handler transaction (any `TenantConnection`)       | module schemas, `core`, `meta`, `audit`, `events`, sends to `queue.q_*`; not the index registry or the migration ledgers |
| `worker`   | the worker's own connections: outbox dispatch, queues, scheduler, audit and index upkeep | `events`, `queue`, `audit`, the index registry and the catalogue rows it needs; **no business data**                     |
| `platform` | platform administration (module installs, tenant provisioning, the platform API)         | every kernel schema but `migrations`, and module schemas                                                                 |
| `cli`      | the `erp` CLI and the developer MCP server                                               | every kernel schema and module schemas                                                                                   |

No component reaches identity data: it lives in the sign-in sidecar's own
database ([ADR 0012](adr/0012-identity-database.md)), read through the
sidecar's internal API (`erp_core.identity`).

- **Run time.** Every statement on a `TenantConnection` and every write
  through `erp_core.data.writes` is checked against the current component
  (`current_component()`); a refused table raises `ComponentAccessError`
  before the statement reaches Postgres. `acting_as(Component.WORKER)`
  declares the component for a block, and tasks started inside inherit it.
  The worker process runs as `worker` and opens its job transactions as
  `engine`; the `erp` CLI runs as `cli`. Code with no component declared
  is not checked.
- **CI.** `uv run python tools/ci/check_component_tables.py` maps each
  source file to a component (`COMPONENT_CODE`, first matching pattern;
  kernel and module code is engine code unless listed) and fails when an
  SQL literal or a `Table("schema.table", ...)` declaration names a table
  the component may not reach. It reuses this guard's SQL folding, so a
  table name built at run time is left to the runtime check. Test helpers
  (`erp_core.testing`) belong to no component.
- **No allow-list.** To change access, change the declaration (reviewed
  like any access rule) or move the code to the component that owns the
  table.

## Schema rules

- Every tenant table has `tenant_id uuid not null`, leading its indexes.
- A table that others reference has a unique `(tenant_id, id)` key
  (every entity table has one), and references
  between tenant tables are composite `(tenant_id, x)` foreign keys
  (`erp_core.kernel.schema`, module metadata).
- A metadata link to the same module, the kernel or a module in `depends`
  is such a foreign key too, generated from the metadata
  ([ADR 0013](adr/0013-generated-module-schemas.md)). A link to a module the
  linking one only `uses` is a plain `uuid` column, because the target may be
  absent. The engine validates every link in the tenant either way.
- The audit actor is Python context of the engine transaction
  (`erp_core.kernel.audit`), never a session setting; it grants nothing.
- Postgres holds one application role and no per-component grants
  (issue #362); which tables each component reaches is declared in code
  (see Component access below). The sign-in sidecar's `erp_auth` role
  connects only to the separate identity database and holds nothing in
  the main one (`db/tests/009_tenant_isolation_test.sql` pins it).

## Tables with the records of many entities

`core.record` and `core.record_row` hold the records of all
[entities made in the app](custom-entities.md). A statement on them has to name the
entity as well as the tenant (`entity_id = $2`), or read from
`CompiledEntity.from_sql()`, which does. The runtime guard refuses any other in every
mode but `off`: a record read under another entity would be shown with that one's
rights. The names of the partitions and the names without the schema count as the tables.

## Tests

- pgTAP keeps constraints, triggers and grants:
  `db/tests/009_tenant_isolation_test.sql` asserts that no table has row
  security and no policy exists; `db/tests/055_tenant_integrity_test.sql`
  covers the composite keys.
- Python isolation suites prove isolation through the API, as tenant A
  against tenant B's ids: `apps/api/tests/test_isolation.py` (every kernel
  route), `test_isolation_entities.py` (every entity through the generic
  routes), `test_isolation_modules.py` (every module route, and submit,
  cancel and amend) and the scenarios in `modules/*/tests/*isolation*`.
- Query reports (reporting module) are refused at registration unless
  `analyze()` proves every table anchored to `:tenant_id`.

### A new module route, job or submittable record type

`test_isolation_modules.py` takes the routes from the app, so a route a module
adds fails it until `modules/<name>/tests/<name>_attacks.py` says how to
attack it. `apps/api/tests/isolation_kit.py` has the classes.

| Entry in `ROUTES` | For a route that | The walk                                                                        |
| ----------------- | ---------------- | ------------------------------------------------------------------------------- |
| `Attack`          | takes ids        | sends B's ids one at a time and all at once, expects the answer of a made-up id |
| `NoIds`           | takes no id      | checks that none is declared, and that the answer shows nothing of B            |
| `SharedNames`     | names in path    | the same, and each path value is a record type or a report a module ships       |

Both companies have the same administrator, so a check of the person cannot
stand in for a missing check of the company. An answer must show nothing of
B, the files it hands out included: ZIPs and PDFs are opened.

- **Every id is sent.** Each `uuid` a route declares, in the path, query or
  body, has to be in a request of one of its attacks
  (`no attack sends ['query.warehouse']`). In a query with several ids each is
  also sent without the others, as the check of an optional one can hide a
  missing check of another.
- **Free-form bodies say what they hold.** For a body read from the request, or
  a `dict` field, state `holds`: `("json.filters.value[]",)`, or `()` when no
  id can stand in it. The walk then expects these places to be sent too.
- **Both sides.** An `Attack` also runs the request with A's own ids, which has
  to do the work: a request refused whoever owns the documents proves nothing.
- **Suspended companies.** The attack with all of B's ids is sent once more while B
  is suspended, and so is each job's message: that a company is suspended is nobody
  else's business. There is nothing to write for this. In a suspended company itself
  every route answers `403` `tenant_suspended`; `test_tenant_access.py` takes the
  routes from the app and lists the few that belong to no company.
- **Service accounts.** A route open to them names the scopes in `account`, and
  is attacked as one too.
- **Counts and sums.** After a module's attacks a third company makes the same
  records, and A's reading requests have to answer as before. There is nothing
  to write for this.
- **What A's rows may say of B.** No row of A may hold the id of a record of
  B's. The audit log, the outbox (`events.outbox`) and a table an attack names
  in `keeps` write down what was asked, so an id that A sent may stand there,
  and nothing else of B's: not an id A never had, and not B's name. An event
  holds whatever the code puts in it, and webhooks send it out.
- **`keeps`** names such a table of A's, for that attack, such as the filter a
  report run keeps. Say why it cannot reach B's record.
- **Settings that differ.** Where both companies are set up alike, reading the
  other one's row gives the same answer. `DIFFERENT` gives B another value and
  says what A must still be answered with: today the base currency, the
  exchange rate and the purchase approval limit. B stores it after A is made
  and before A has its own, so a query that takes the first row takes B's.
- **`known`** is for a hole that has a ticket. It names the problems the walk
  finds, and the walk fails once it finds none of them: remove it with the fix.

Every worker job and event handler needs an entry in `JOBS`: a `Job`, which
leaves a record waiting and names it in a message, or an `IdlessJob` with the
reason its message names none. The runner gets a message of A's with B's
record: it must do what it does with a made-up one, which is nothing.

The walk runs **no `@scheduled` job** by itself, as their messages name
nothing: only those in a `CLEANUPS` list, run for A while B has a record that
is as due (today the report clean-up). The others, among them those that delete
old records and files in compliance, import and export, notifications,
webhooks and the worker, rest on the static check of their SQL, the guard in
their own tests, and those tests, which do not all set up a second company.

Every record type with `submittable: true` needs a `Submittable` in
`DOCUMENTS`. `ENVIRONMENT`, `CACHES` and `PATCHES` hold what a module's routes
and jobs need set, and what keeps them from reaching outside the machine.

```bash
uv run --all-packages --all-groups pytest apps/api/tests/test_isolation_modules.py -k labels
```
