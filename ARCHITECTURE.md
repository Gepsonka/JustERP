# ERP Platform: Architecture and Extensibility System

**Stack:** PostgreSQL + BetterAuth sidecar (identity) + RustFS (S3 files) + FastAPI (core engine and modules, incl. the SSE realtime stream) + React with shadcn/ui
**Goal:** A fully fledged ERP that is as customizable and extensible as Odoo or ERPNext.
**Status:** Design proposal, version 0.1

---

## Table of Contents

1. Vision and Design Principles
2. Technology Stack
3. High-Level Architecture
4. Core Concepts (Glossary)
5. Tenancy Model
6. Data Layer
7. Metadata System
8. Customization Layers
9. Module System
10. Extension Mechanisms
11. Request Lifecycle
12. Generic API
13. Events, Jobs, and Integrations
14. Remote Modules (Out-of-Process FastAPI Services)
15. Authentication and Permissions
16. Workflow Engine
17. Frontend Architecture
18. Reporting
19. Audit, Versioning, and Compliance
20. Core Business Services
21. Repository Layout and Developer Workflow
22. Testing Strategy
23. Security Considerations
24. Performance and Scaling
25. Worked Example: Building a Module End to End
26. Roadmap
27. Decisions

---

## 1. Vision and Design Principles

### Vision

A modern ERP where **every business object is described by metadata**, rendered by a **generic engine**, and extended by **installable modules** written in Python (FastAPI) and React. Administrators can customize fields, forms, workflows, permissions, and reports **without writing code**. Developers can extend anything **without editing another module's source**.

### Principles

- **Metadata first.** Entities, fields, views, workflows, and permissions are data. The UI, API, validation, and reports are generated from that data.
- **Extend, never fork.** Modules add to or modify other modules through declared extension points (patches, hooks, controller mixins, slots). Core code is never edited by modules.
- **Customizations survive upgrades.** Tenant customizations are stored as separate layers on top of module definitions, so module upgrades never overwrite them.
- **The database is the source of truth.** Integrity rules that must never break (keys and references that cannot cross tenants, balanced ledgers, non-negative stock where required) are enforced in PostgreSQL with constraints and keys, not only in application code. Tenant isolation itself is enforced by the engine, which scopes every statement by tenant and refuses SQL it cannot prove scoped (6.4).
- **One write path.** Every write goes through the core engine so hooks, permissions, audit, and events always run. No direct client writes to business tables.
- **Append-only for money and stock.** Financial and inventory effects are ledger entries. Balances are derived, never edited.
- **Boring infrastructure.** Prefer PostgreSQL features (queues, cron, LISTEN/NOTIFY) over adding new infrastructure until scale demands it.
- **One codebase, two ways to run it.** JustERP must be easy to self-host (a few commands, one tenant, no outside accounts) and must also run as a hosted multi-tenant service operated by the maintainer for everyone, with modules installed at runtime. Neither is a fork or a special case of the other (9.15).

---

## 2. Technology Stack

| Layer          | Technology                                         | Purpose                                                      |
| -------------- | -------------------------------------------------- | ------------------------------------------------------------ |
| Database       | **PostgreSQL 17** (any host, only `pgcrypto`)      | Business data, metadata, audit, outbox                       |
| Auth           | **BetterAuth sidecar** (`apps/auth`, Node 22)      | Sign-in, sessions, password reset, JWT issuance (JWKS)       |
| Files          | **RustFS (S3)**                                    | Attachments, generated PDFs, imports                         |
| Realtime       | **API SSE stream** (`GET /api/v1/realtime/stream`) | Live list and form updates                                   |
| Queues         | **Postgres queue (`queue.*`)**                     | Background jobs, event delivery                              |
| Scheduling     | **Worker scheduler** (`@scheduled`)                | Recurring jobs (reorder checks, recurring invoices)          |
| Core engine    | **FastAPI** (Python 3.12+)                         | Generic API, metadata compiler, hooks, permissions           |
| ORM / SQL      | **SQLAlchemy 2.0 (async) + asyncpg**               | Dynamic queries built from metadata                          |
| Validation     | **Pydantic v2**                                    | Dynamic models generated from metadata (`create_model`)      |
| Workers        | **Python worker process** (same codebase)          | Async event handlers, PDFs, imports, heavy jobs              |
| Modules        | **Python packages + FastAPI routers**              | In-process extensions                                        |
| Remote modules | **Standalone FastAPI services**                    | Isolated or third-party extensions                           |
| AI access      | **MCP server** (Python, FastMCP, stdio)            | Structured tools for agents: metadata, module status, docs   |
| Frontend       | **React + TypeScript + Vite**                      | Single-page app                                              |
| UI kit         | **shadcn/ui + Tailwind**                           | Component library                                            |
| Icons          | **lucide-react**                                   | The only icon set; modules name icons by their Lucide name   |
| Charts         | **Recharts**                                       | The only plotting library; series use the theme chart tokens |
| Data fetching  | **TanStack Query**                                 | Caching, mutations                                           |
| Client state   | **Zustand**                                        | Session/tenant, toasts, palette, presence (no server data)   |
| Tables         | **TanStack Table**                                 | List views, grids, child tables                              |
| Routing        | **TanStack Router** (or React Router)              | Typed routes, module routes                                  |
| Forms          | **React Hook Form + Zod**                          | Zod schemas generated at runtime from metadata               |
| PDFs           | **WeasyPrint** (in worker)                         | Print formats (invoices, delivery notes)                     |

---

## 3. High-Level Architecture

```
+--------------------------------------------------------------------+
|                         React + shadcn/ui                          |
|  Metadata renderer (Form / List / Kanban / Report views)           |
|  Widget registry  |  Slot registry  |  Module routes  |  Actions   |
+-----------+-----------------------------------------+--------------+
            | HTTPS (JWT, incl.          | /auth/* (session cookie,
            |  realtime SSE stream)      |  sign-in, GET /auth/token)
            v                            v
+-----------------------------------+  +-------------------------+
|        FastAPI Core Engine        |  | BetterAuth sidecar      |
|                                   |  | (apps/auth, Node)       |
|  Auth middleware (JWT verify via  |  |  sessions, passwords,   |
|   the sidecar's /auth/jwks)       |  |  ES256 JWT + JWKS,      |
|  Internal admin client ---------->|  |  /internal/v1 (engine)  |
|   (/internal/v1, bearer secret)   |  +------------+------------+
|  /internal/v1/token-claims <------+---------------| claims for each token
|   (internal port, bearer secret)  |               | SQL as erp_auth, identity
|                                   |               | database only (ADR 0012)
|  Metadata compiler + cache        |
|  Realtime SSE stream (LISTEN fan- |
|   out, tenant-scoped by token)    |
|  Permission engine                |
|  Generic resource API             |
|  Controller chain (hooks)         |
|  Workflow engine                  |
|  Query builder (filter DSL)       |
|  Module loader + registries       |
|                                   |
|  +-----------------------------+  |      +-------------------------+
|  | In-process modules          |  |      | Remote modules          |
|  |  crm, sales, inventory,     |  |<---->| (separate FastAPI apps) |
|  |  accounting, hr, ...        |  | HTTP |  signed webhooks,       |
|  +-----------------------------+  |      |  service-account JWTs   |
+----------------+------------------+      +-------------------------+
                 | SQL (asyncpg, per-request tenant context)
                 v
+--------------------------------------------------------------------+
|           PostgreSQL 17 (plain; only the pgcrypto extension)       |
|  main db: meta.*  core.*  <module schemas>  audit.*  events.*      |
|  identity db (<main>_identity): identity.*, reached by the sidecar |
|  constraints + composite tenant keys   triggers   queue   notify   |
+----------------+---------------------------------------------------+
                 | queue / outbox
                 v
+-----------------------------------+     +--------------------------+
|        Python Worker(s)           |---->|   RustFS (S3)              |
|  Async hooks, webhooks, PDFs,     |     |   (attachments, PDFs)    |
|  imports/exports, scheduled jobs  |     +--------------------------+
+-----------------------------------+
```

### Responsibilities at a glance

- **Frontend** never writes to the database directly. It reads compiled metadata and calls the generic API. It may subscribe to Realtime for live updates.
- **Core engine** owns every write: validation, permissions, hooks, naming, audit, and events.
- **Auth sidecar** (BetterAuth) owns identity only: sign-in, sessions, passwords, email verification and token issuance. Tenancy, roles and invitations stay in the kernel (15.1).
- **PostgreSQL** guarantees integrity and tenant isolation, even if application code has a bug.
- **Workers** handle everything slow or retryable.
- **Modules** plug into all of the above through registries.

---

## 4. Core Concepts (Glossary)

| Term              | Meaning                                                            | Odoo / ERPNext equivalent     |
| ----------------- | ------------------------------------------------------------------ | ----------------------------- |
| **Entity**        | A business object type (Customer, Sales Order) defined by metadata | Model / DocType               |
| **Document**      | One record of an entity                                            | Record / Document             |
| **Field**         | A typed attribute of an entity                                     | Field / DocField              |
| **Child entity**  | A line-item table owned by a parent (Sales Order Item)             | One2many / Child Table        |
| **View**          | A layout definition (form, list, kanban, calendar)                 | View (XML) / Form layout      |
| **Module**        | An installable package of entities, views, logic, and UI           | Addon / App                   |
| **Controller**    | Python class holding an entity's business logic                    | Model methods / Controller    |
| **Hook**          | A function run at a lifecycle point (before save, on submit)       | Overrides / doc_events        |
| **Patch**         | A declarative change one module makes to another's metadata        | `_inherit` / view inheritance |
| **Customization** | A tenant-level change made by an admin in the UI                   | Studio / Customize Form       |
| **Docstatus**     | 0 = Draft, 1 = Submitted, 2 = Cancelled                            | docstatus                     |
| **Tenant**        | One customer organization                                          | Database / Site               |

---

## 5. Tenancy Model

### Decision: shared database, shared schema, `tenant_id` on every row

| Option                          | Pros                                                       | Cons                                               | Verdict                         |
| ------------------------------- | ---------------------------------------------------------- | -------------------------------------------------- | ------------------------------- |
| **Shared schema + `tenant_id`** | One migration path, cheap, simple ops, one database to run | Custom fields cannot be real per-tenant columns    | **Chosen**                      |
| Schema per tenant               | Real per-tenant columns possible                           | Grants per schema, migrations multiply             | Rejected                        |
| Database per tenant             | Full isolation, real columns                               | Expensive, heavy ops, cross-tenant tooling is hard | Offer later as "dedicated" tier |

### Consequences

- **Module-defined fields** are real columns (created by module migrations, same for all tenants).
- **Tenant custom fields** live in a `custom` JSONB column, described by metadata, with optional per-tenant partial expression indexes (see Section 6).
- **Isolation** is enforced by the engine: every statement on a tenant table carries `tenant_id = <request tenant>`, proven by a SQL analysis at runtime (tests) and in CI (6.4). PostgreSQL has no row-level security; it keeps cross-tenant references impossible with composite `(tenant_id, …)` keys.
- A **dedicated tier** (one database per large customer) can run the same code later, because nothing in the design assumes multiple tenants share a database.
- **Self-hosting is the one-tenant case** of the same system, and the hosted service is the many-tenant case: nothing may assume either a single tenant or a fixed, build-time module set (9.15).

---

## 6. Data Layer

### 6.1 Schemas

| Schema        | Contents                                                                                                    |
| ------------- | ----------------------------------------------------------------------------------------------------------- |
| `core`        | tenants, users, roles, user_roles, settings, naming counters, attachments, comments                         |
| `meta`        | entities, fields, views, workflows, permissions, reports, customizations, installed modules, compiled cache |
| `<module>`    | One schema per module: `crm`, `sales`, `inventory`, `accounting`, `hr`                                      |
| `audit`       | Change log and document versions                                                                            |
| `events`      | Outbox table, delivery log, webhook subscriptions                                                           |
| `rm_<module>` | Managed entity tables generated for a remote module (14.3)                                                  |

### 6.2 Standard columns on every entity table

| Column                       | Type                                | Purpose                                                             |
| ---------------------------- | ----------------------------------- | ------------------------------------------------------------------- |
| `id`                         | `uuid` (v7 preferred, time-ordered) | Primary key                                                         |
| `tenant_id`                  | `uuid not null`                     | Tenant isolation                                                    |
| `name`                       | `text`                              | Human-readable identifier from naming series (e.g. `SO-2026-00042`) |
| `docstatus`                  | `smallint default 0`                | 0 Draft, 1 Submitted, 2 Cancelled                                   |
| `workflow_state`             | `text`                              | Current workflow state (if a workflow applies)                      |
| `owner_id`                   | `uuid`                              | Creator, used by record rules                                       |
| `created_at`, `created_by`   | `timestamptz`, `uuid`               | Audit                                                               |
| `modified_at`, `modified_by` | `timestamptz`, `uuid`               | Audit                                                               |
| `version`                    | `integer default 1`                 | Optimistic locking                                                  |
| `custom`                     | `jsonb default '{}'`                | Tenant custom field values                                          |
| `deleted_at`                 | `timestamptz`                       | Soft delete                                                         |

**Child tables** add `parent_id`, `parent_field`, and `idx` (row order).

**Unique constraint:** `(tenant_id, name)` on every parent entity table.

### 6.3 Generated table definitions

The entity definition (7.3) is the only description of a module's tables, and `erp_core.kernel.schema` that of the kernel's own (ADR 0013). `erp_core.schema.compiler` turns it into SQLAlchemy Core tables under `MetaData(schema="<module>")`, with no ORM classes and no database, and `erp db revision <module>` writes the difference to the committed migrations as the next SQL file:

```bash
erp db revision sales -m add_currency   # modules/sales/migrations/0002_add_currency.sql, for review
erp db revision core -m add_x           # the kernel: db/migrations/NNNN_add_x.sql
erp db check                            # CI: metadata and migrations must agree
```

- **Every entity table** gets the standard columns (6.2), `unique (tenant_id, name)` (parents only), a unique `(tenant_id, id)` index and the default access paths. Child tables add the parent linkage and a foreign key to their parent with `ON DELETE CASCADE`.
- **Fields** give the column type (7.2), `NOT NULL` (`required`, or a default), `DEFAULT`, a `CHECK` for `options.choices` and a tenant-scoped unique index for `unique`. Every `numeric` column refuses NaN and Infinity. A field's `column` block states where the database differs from the form; the entity's `checks` and `indexes` hold the rest.
- **Columns no user sees** are listed under the entity's `internal_columns`; **tables without an entity** (job records, logs, secrets) are `Table` classes next to the entities. Both use one column grammar (`erp_core.definitions.column`).
- **Ledgers** (Section 20): the `ledger` block generates the posting-link columns and the `<table>_balance` cache.
- **Links** follow the dependency between the modules (9.12): the module itself, the kernel and `depends` get a composite foreign key `(tenant_id, <field>)` with an explicit `on_delete` (`restrict` by default) and an index `(tenant_id, <field>, id)` that also serves filters and paging (or a declared one that starts with the field), `uses` gets none, and anything else fails the build.
- **The drift check** builds both sides, the migrated schema and the compiled one, on a scratch database and compares what Postgres prints for every column, constraint and index, so CHECK and default changes count. Database objects the metadata does not know (functions, triggers, policies, views, extra columns) fail it too, compared by their full definition, and so does a module that changes anything outside its own schema except the columns its patches add. A patch column is compiled like a field of its own table and must match exactly: type, `NOT NULL`, default, checks, foreign key and indexes.
- **Custom fields** stay in the `custom` JSONB column (6.5): tenants never change the DDL.

**The kernel follows the same rules.** Its tables (`core`, `meta`, `events`, `queue`, `audit`) are SQLAlchemy Core definitions in `erp_core.kernel.schema`, one file per schema, and its entities (Company, Comment, Tax Settings, User View Settings) are definitions in `erp_core.kernel.definitions` that go through the module compiler. `erp db revision core` writes the platform migrations and `erp db check` compares them. The write layer (`erp_core.data.Table`) takes its columns and keys from the same definitions, so no column list exists twice. What a definition cannot express is in four short hand-written files in `db/migrations`, marked `HAND-WRITTEN`: the schemas, extension and id function (`0001`), the audit partitions (`0003`), the first rows (`0004`) and the privileges (`0005`).

### 6.4 Tenant isolation in the engine

PostgreSQL has **no row-level security and no policies**: the engine isolates tenants. Every request or job transaction runs on a `TenantConnection` (`tx.connection`, package `erp_core.data`) that carries the tenant, and every statement on a tenant table carries `tenant_id = <request tenant>` as a bound parameter:

```python
await tx.connection.fetch(
    "SELECT id FROM sales.sales_order WHERE tenant_id = $1 AND status = $2",
    tx.connection.tenant_id,
    "open",
)
```

- **Scoped query builders.** `EntityStore` (metadata entities) and `TableStore` (plain module tables) add `tenant_id = $1` (and `deleted_at IS NULL`) to every query they build; the generic API, the filter compiler and reports go through them. Raw SQL is for what they cannot express.
- **Proof, not convention.** `erp_core.data.analyze()` (sqlglot) proves that each tenant-table reference is anchored: `alias.tenant_id = $n`, a join to an anchored table, `USING (tenant_id)`, or an `INSERT` whose `tenant_id` comes from `$n`. `core."user"` is reachable only by `id = $n` or through an anchored membership table; `core.tenant` is keyed by `id`. `GLOBAL_TABLES` lists the relations without tenant data (a test keeps it in sync with the catalogue).
- **Runtime guard.** The connection checks every statement: the analysis must prove it, and every tenant predicate must be bound to the connection's tenant. `ERP_TENANT_SQL_GUARD` decides what a failure does: `log` (the default in production and everywhere outside tests) emits a structured `tenant_sql_guard` warning with the statement fingerprint and the reason, never a parameter value, and lets the statement run; `enforce` (every pytest run, through the `erp_core.pytest_plugin` plugin) raises `TenantScopeError`; `off` is an explicit opt-out.
- **CI guard.** `tools/ci/check_tenant_sql.py` runs the same analysis on every SQL literal in runtime Python (kernel, apps, modules, CLI) and fails on module code that bypasses the tenant connection (`get_pool()`, `asyncpg.connect()`, `unscoped`). What it cannot prove (dynamic SQL built from scoped pieces, deliberate cross-tenant platform work) is listed per function, with a reason, in `tools/ci/tenant_sql_allowlist.toml`; a stale entry fails.
- **Integrity stays in the schema.** Every entity table has a unique `(tenant_id, id)` index, references between tenant tables are composite `(tenant_id, x)` foreign keys (`erp_core.kernel.schema`, module metadata), and the kernel references without one (a grant's role, a bundle's role and profile, a profile assignment, a document share's users) are checked by kernel write hooks (`erp_core.kernel.access_guards`, #360). Metadata links to the own module, the kernel or a `depends` module are such foreign keys, generated from the metadata (6.3); a link to a module that is only used (`uses`) is a plain `uuid` column, because its target may be absent. The engine validates every link in the tenant.
- **Actor context.** Each engine transaction carries its user as the audit actor in Python context (`erp_core.kernel.audit`), never a session setting. It grants nothing.
- **One application role.** The API, the worker and the CLI connect with one URL, `DATABASE_URL`, the role that owns the database and runs the migrations (#362). Which part of the backend may reach which tables is declared and enforced in the data layer (6.8), not by Postgres grants. The sign-in sidecar's data lives in a separate identity database on the same instance (15.1, ADR 0012); the sidecar keeps its own login, `erp_auth`, which may connect to that database only.
- **Only the engine reads or writes business tables.** Business data is reachable only by engine code: the worker's own connections, the outbox dispatcher and maintenance reach no module schema (6.8), and no client ever connects to the database: the API is the only way in. Direct reads would let a caller see every column of a tenant's rows, skipping field permissions and record rules (Section 15.4).
- **Realtime does not read business tables** either. Live updates use the API's server-sent events stream on private, tenant-scoped subscriptions, published by the worker from the outbox (Section 17.3).

### 6.5 Custom field storage and indexing

Tenant custom fields are stored in `custom` JSONB:

```json
{ "loyalty_tier": "gold", "delivery_window": "morning" }
```

- **Validation:** the engine validates values against field metadata (type, options, required) before writing.
- **Querying:** the query builder translates `loyalty_tier = gold` into `(custom ->> 'loyalty_tier') = 'gold'`. A field of another type is read as that type, but only in the tenant's own rows: `CASE WHEN tenant_id = $1 THEN JSON_VALUE(custom, 'strict $."score"' RETURNING bigint) END`. Tenants share the table, the same field can hold another tenant's text, and a condition on `tenant_id` beside a cast does not keep Postgres from evaluating it for that text first. `JSON_VALUE` gives NULL where a cast fails: a stored value that does not fit its field's type counts as empty in every filter, total, list, form, report, print and export, and stays stored as it is. `erp_core.custom_values` builds the expression for filters, links, aggregates, reports and indexes, and the tenant SQL guard (6.4) finds the usual casts made any other way.
- **Indexing:** a custom field marked `in_filter` can have a partial expression index for one tenant. The worker proposes candidates on large tables, and an administrator requests the index (`erp_core.metadata.indexes`, ADR 0006):

```sql
create index sales_order_cf_score_<hash>_<tenant>
  on sales.sales_order ((case when tenant_id = '<tenant uuid>' then json_value(custom, 'strict $."score"' returning bigint) end))
  where tenant_id = '<tenant uuid>'
    and (case when tenant_id = '<tenant uuid>' then json_value(custom, 'strict $."score"' returning bigint) end) is not null;
```

- **Index rules:**
  - The API never builds an index: an administrator of the installation requests it from the command line (tenants runbook). That request builds the index, its statistics and its registry row in one transaction, so a failure leaves nothing behind. `ANALYZE` runs after the commit, because it can take long and writes would wait for it; if it fails, the index stays, and autovacuum gathers the statistics later. It is a plain `create index`: writes to the table wait until it is done. If the table is in use for more than 5 seconds, the request gives up and can be repeated.
  - The index goes with its field. When a tenant deletes the field, a worker job drops the index right after the commit; if the table stays busy, the nightly clean-up does. A field created again with another type gets an index of its own type.
  - Every partial index on a shared table adds write cost for **all** tenants, because each insert or update checks every index predicate. Custom-field indexes are capped per tenant (default 20, `core.custom_field_index_quota`). Without an index a field stays filterable, by reading the tenant's rows.
  - Date, datetime and time fields cannot be indexed: what a text means as a date depends on session settings.
  - Nothing that covers the whole table (statistics, constraints, generated columns) may cast a custom value outside that `CASE`: one value that does not fit fails the statement for all tenants.
- **Deleting a field and using its name again** (`erp_core.metadata.custom_fields`): the values stay in the records, and `meta.deleted_custom_field` remembers the field's type and whether it held personal data. A new field of the same name and type gets them back, and is personal data again unless whoever adds it says `personal_data: false`. One of another type is refused as long as any record of the tenant has a value, drafts, submitted and cancelled documents, child rows and soft-deleted rows included: nothing is converted, and nothing is thrown away unasked. A Tenant Admin can clear the old values, after confirming the field and the number of records. That runs in portions with a transaction each, is audited per record, and is allowed on submitted and cancelled documents, because no field shows those values. An anonymization removes them too, from every record and child row in its scope and from their history, because nobody can tell any more whether they were personal, and the export of a person's data lists them. The type of an existing field cannot be changed in the API; a configuration file that changes it follows the same rule.
- **Links:** a custom field of the type `link` points to a shipped entity or to one made in the app (6.9). It has no foreign key; deleting the target asks for such links first (`erp_core.custom_entities.links`).
- **Promotion path:** if a custom field becomes universally useful, a module can adopt it as a real column with a data migration that moves values out of JSONB.

### 6.6 Connection pooling note

Put **PgBouncer in transaction mode** in front of Postgres when many API and worker replicas share it. asyncpg prepared statements must then be disabled (`statement_cache_size=0`, which the engine and worker pools already set); session mode and direct connections work too. Every request runs in one transaction and binds its tenant as a query parameter; the engine sets no session state (the audit actor is Python context), so transaction pooling never leaks context between clients. The sidecar (`erp_auth`) and the migrate job connect the same way; run `erp db migrate` through a direct connection or session mode, because its advisory lock is session-level.

### 6.7 Single write path and write hooks

Every `INSERT`, `UPDATE` and `DELETE` on kernel and module tables goes through one layer, `erp_core.data.writes` (issue #356): the API (including the document engine's parent and child rows), the worker, jobs, imports, the platform API, the CLI and every module. Reads stay raw SQL, scoped by the tenant connection (6.4). This is what lets database triggers move into Python (#357 to #360): a rule enforced in a hook only holds if no write bypasses it.

- **Declared tables.** Each physical table has exactly one `Table("schema.table", columns=(...), key=(...))`: kernel tables shared by several packages live in `erp_core.tables`, module tables inside their module, and tables built at runtime from metadata (entity tables, ledgers) are derived from the compiled metadata. A process-wide registry refuses a second, different definition of the same name, and a tenant table cannot drop its tenant column (`core.tenant`, keyed by its own `id`, is the one table written without one). Identifiers come only from the declaration, values are always bound, and for a tenant table the layer injects the tenant into every inserted row and every `WHERE`, so writes still pass the tenant guard.
- **Operations.** `insert` / `insert_many` (one multi-row statement per batch, chunked under the parameter limit), `update` (by key) / `update_where`, `delete` / `delete_where`, `upsert` / `upsert_many` (`ON CONFLICT` on a key, a partial unique index through `conflict_where`, a key without the tenant column through `tenant_in_conflict=False`, or untargeted `DO NOTHING` with `conflict=None`). These return the stored rows (`RETURNING *`). Values are plain Python values or a closed set of expressions (`NOW`, `NowPlus`, `NowMinus`, `Coalesce`, `Increment`, `JsonbMerge`, `Append`, `Column`, `Excluded`, `AddExcluded`, `Cast`). Predicates are equality, `IS NULL`, `In` / `NotIn` (lists of values), `InRows` (composite keys), and `Ne`, `Lt`, `Like`, which also compare with another column or the database clock (`Lt(NowMinus(...))`).
- **Write hooks.** `before_write(table, module=...)` / `after_write(...)` run inside the caller's transaction for every write, single, bulk and child rows alike, **once per statement batch** with a list of `RowChange(old, new)` pairs (`old` is `None` for an insert, `new` is `None` for a delete). Before hooks may change inserted values and add assignments to an update or upsert (`event.assignments`, re-checked after the hooks); a write that any hook applies to runs, statement and hooks, in a savepoint, so a raising hook undoes the write even when the caller catches the error (a write without hooks takes no savepoint). Hooks get a tenant-scoped connection for a tenant table and the caller's connection for a global table. A module's hooks are skipped for tenants that do not have the module enabled: enablement is read on the caller's connection (so a change earlier in the same transaction counts) and memoized for that transaction on its `TenantConnection`, which module enable and disable drop; no query runs when no module hook watches the table. With `tenant_in_conflict=False` a before hook may see `RowChange(None, proposed)` for a row that is then neither inserted nor updated because another tenant holds the key.
- **No hooks, no cost.** A table without hooks pays nothing: no pre-read, one statement per batch. With hooks, the old rows come from one locked `SELECT` per batch (`FOR NO KEY UPDATE`, the lock of the `UPDATE` itself; `FOR UPDATE` for a delete). Hot paths stay set-based: ledger posting is one entry insert and one balance upsert per posting, and tests pin those statement counts.
- **One escape hatch.** Statements the API cannot express (`INSERT ... SELECT`, a sub-select purge, a deliberate write across all tenants with `all_tenants=True`) go through `raw_write(conn, table, sql, ..., op=..., pre_read=...)`. It returns whatever the statement returns; when the table has hooks it requires `RETURNING *` and a pre-read predicate and still fires them (raw inserts and upserts run in a savepoint, so a raising hook undoes them). Every use is listed with a reason in `tools/ci/raw_write_allowlist.toml`.
- **CI guard.** `tools/ci/check_raw_writes.py` reuses the tenant guard's SQL folding and fails on `INSERT`, `UPDATE`, `DELETE`, `MERGE`, `TRUNCATE` and `COPY ... FROM` literals (and the asyncpg COPY helpers) outside `erp_core.data`; migrations are `.sql` files and out of scope.
- **Modules and tests.** Modules reach the layer through `erp_core.sdk` (SDK 1.1.0; 1.2.0 adds `register_document_rules`; 1.3.0 adds `audit_table`, `unaudit_table`, `audit_scrub`; 1.4.0 adds `queue_send`, `QueueError`, `publishing_transaction`; 1.5.0 adds `member_emails`, the only sign-in data modules read: modules never import `erp_core.identity`, which also ends sessions; 1.6.0 adds `skip_workflow` to `submit_document` and `cancel_document`, section 16; 1.7.0 adds `provided_fields`, `amended_from`, `features` and `services` to `HookContext`, section 10.3; 1.8.0 adds `sees_every_row` to `erp_core.sdk.query`, section 15.3; 1.9.0 adds the `before_transition` document hook, section 16; 1.10.0 adds `order_sql` to `SortPlan`; 1.11.0 adds `new_rows` to `HookContext`, section 10.3; 1.12.0 adds `alias` to `read_spec` and `resolve_link_column`; 1.13.0 adds `emptied_fields` to `HookContext`, section 11; 1.14.0 adds `erp_core.sdk.files` and `field_labels`, section 15.4; 1.16.0 makes `row_to_document` take the entity's spec, so that a custom value that does not fit its field is empty, and adds `live_custom_fields`, section 6.5, and `lock_records`; 1.17.0 adds `FileSource` with `ctx.files.provide` for the page "My files", and `erp_core.sdk.language`; 1.18.0 adds `repeat_safe` to `erp_core.sdk.http`; 1.20.0 adds `amount_currency` and `places_sql` to `erp_core.sdk.query`, section 18; 1.21.0 adds `read_documents`; 1.22.0 adds `documents_of`; 1.24.0 adds `erp_core.sdk.written`, which reads numbers and dates of files as they are written; 1.25.0 adds `erp_core.definitions`, section 7.3; 1.26.0 adds `erp_core.time_zones`; 1.27.0 adds `forget_copies`, `keeps_copies`, `record_name` and `ANY_RECORD`, for a module that erases personal data or keeps copies of records, section 13.1; 1.28.0 lets `qualified` return a query in brackets for an entity made in the app, section 6.9; 1.30.0 adds `enqueue_job`, the one way to send a job, section 13.3; 1.31.0 adds `delete_document`). `erp_core.testing.InMemoryTables` is the in-memory double: the same write functions, validation, tenant scoping, hook batches and rollback on failure without Postgres, checked against Postgres by a parity test. It models the key, declared `unique` sets and `defaults`, not types, CHECK or foreign keys.
- **Audit (#357).** The audit trail is a kernel after-write hook on every audited table (`erp_core.kernel.audit`), its catalogue part a catalog loader; foreign-key cascades are audited from the parent's delete hook.
- **Module guards (#359).** The accounting, payments and webhooks triggers are module-owned after-write hooks, registered in each module's `register()`: balanced vouchers, posting guards and the account, fiscal-year and period guards (`erp_accounting.guards`), the allocation guard and the matched statement line lock (`erp_payments.guards`), and the subscription cleanup (`erp_webhooks.cleanup`). Each checks its batch with a few set-based queries, takes row locks where the trigger relied on statement atomicity (payments `FOR UPDATE` before summing allocations, fiscal-year rows before period checks, periods `FOR SHARE` before posting; the fiscal-year overlap check locks the tenant's `core.tenant` row `FOR NO KEY UPDATE`, because the year rows it races with may not exist yet; no advisory locks), reads other modules only through their services, and refuses with the same API error the trigger produced. The base currency (#443) is guarded on the tenant's `invoicing.invoice_settings` row: accounting's before-insert hook on `gl_entry` asks Invoicing, through its service, to store the currency in force, and Invoicing's own hook on the settings (`erp_invoicing.ledger_currency`, for every tenant, because a configuration apply writes the settings of a disabled module too) refuses a change once the ledger has entries. A posting holds the row `FOR SHARE` (the one that stores the currency `FOR NO KEY UPDATE`), before any ledger lock, and a change holds it `FOR NO KEY UPDATE`, so each sees what the other did. The USD default counts as nobody's choice: only invoices and payments, which show their base currency, store it.
- **Kernel access and tenancy guards (#360).** Kernel write hooks (`module=None`) in `erp_core.kernel.access_guards`, registered by `register_kernel_guards()` at API, worker and CLI startup and when `erp_core.tables` is imported (every guarded table is declared there), replace the former triggers: a tenant gets `Administrator` and `System Manager` on creation; the first grant creates the `core.tenant_member` row; a changed role-profile bundle or assignment resyncs the profile-derived grants (set-based, through the write layer); grants, bundles, assignments and document shares reference their own tenant's roles, profiles and users; the `Administrator` role cannot be removed or renamed; one rule holds for every administrator role (`Administrator`, legacy `Tenant Admin`): a change that removes or moves a grant, deactivates a holder, or deletes a role profile or user (whose foreign keys cascade their grants) must leave the role, if it had an active holder, a grant held by an active member, checked under a lock on the tenant's administrator role rows that membership routes take first, so concurrent changes serialize (a deadlock or serialization failure that still reaches the API answers a retryable 409); and no `meta.tenant_module` row may name `core`. Cascaded rows never reach the hooks, so the deleted parent is guarded instead; deleting a tenant stays unguarded.
- **Kernel document rules (#358).** Kernel write hooks (`module=None`) in `erp_core.kernel.document_guards` replace the lifecycle, child, ledger, version and tree triggers on every entity table. They follow the catalog (`meta.entity`) through `erp_core.kernel.catalog_hooks`, the one entry point for catalog-driven kernel hooks (#357 plugs the audit trail into it): `ensure_catalog_hooks` runs every registered catalog loader once per process, serialised by a per-loop lock with a re-check and applied in one synchronous step, and again after `meta_changed`, module migrations or a metadata sync marked them stale. API and worker startup, every engine transaction, `apply_enable_plan` (before `on_install` seeds, so the CLI and platform routes are covered), the CLI's sample data and the `config_as_code` apply await it; building an entity's write table registers that entity, and a reload drops the rules of tables that left the catalog. They go first among a table's before hooks, ahead of module hooks and of any other kernel hook (the #360 access guards watch no entity table today), and a kernel re-check runs last: whatever a module before hook assigned or changed is judged and bumped again before the statement. Submitted and cancelled documents change only `allow_on_submit` fields, `workflow_state` and bookkeeping (the anonymization setting opens exactly the `personal_data` fields), only drafts are deleted, child rows change only under a draft parent of the same tenant (parents read once per batch and locked `FOR SHARE` against a concurrent submit), ledger entries are append-only, tree parents stay live, same-tenant, acyclic and within `max_depth` (one recursive query per batch, serialised per tenant on its `core.tenant` row), and a content change without an explicit `version` gets `version + 1` and `modified_at = now()`. A raw update is judged after its statement, when its rows are known, so its kernel checks run after the module after hooks. The version bump is one assignment per statement: when any row of a batch changes, every row of it is bumped, and a client holding the ETag of an unchanged row of that batch gets a 412. Tree writes serialise per tenant (all tree tables of the tenant). A module table outside the catalog keeps the draft-only delete and the version bump through `sdk.register_document_rules` (Printing's batch, format version and log tables). Refusals keep the API's former answer (400, "rejected by the database"). For an entity with an active approval workflow, `docstatus` and `workflow_state` change only in the write the engine's transition code declares, and new rows start as drafts in the initial state (#410, section 16).
- **Events and the job queue (#361).** Postgres notifies nobody by itself. `erp_core.data.publish` sends what a transaction published once it commits (one message per channel, coalesced; nothing for a rollback or a rolled-back savepoint): the kernel's transactions (requests, jobs, module lifecycle, metadata sync, platform routes, the CLI) open a publish scope; a write outside one publishes at once when autocommitted, or within the foreign transaction, which Postgres delivers at its commit. The metadata tables publish `meta_changed` from a kernel after-write hook (`erp_core.kernel.meta_changed`), the outbox writers wake the dispatcher on `outbox_events` (`erp_core.outbox.publish_outbox`), and the catalogue version is bumped in Python. The job queue is `erp_core.queue` over the plain `queue.q_<name>` / `queue.a_<name>` tables (send, a one-statement `FOR UPDATE SKIP LOCKED` claim with a wall-clock visibility lease, archive, delete, pop, the name rule); the transport stays `pg_notify` until #363.

### 6.8 One database role and component access

Postgres holds one application role and no per-component grants (#362). The API, the worker, the migrations and the CLI all connect with `DATABASE_URL`; deployments use a dedicated role that owns the database and is not a superuser. What each part of the backend may reach is declared in `erp_core.data.components` (`COMPONENT_ACCESS`), the single source of truth, and enforced in the data layer, the way tenant isolation is (6.4).

- **Components.** `engine`: every request transaction and every worker job or event-handler transaction (any `TenantConnection`); business data, the kernel catalogue, the audit log and the outbox; it may send to a queue (`queue.q_*`) but never reads the archives or the queue registry, the index registry or the migration ledgers. `worker`: the worker's own connections (outbox dispatch, queue consumption, the scheduler, audit partition and index maintenance); the queues, the outbox, the audit log and the catalogue rows its maintenance reads, and **no business data** (handlers reach it through engine transactions). `platform`: platform administration on the same connection (module installs, tenant provisioning, the platform API). `cli`: the operator CLI and the developer MCP server. No component reaches identity data: it lives in the sign-in sidecar's own database (15.1), which only the sidecar connects to at run time; the engine asks the sidecar's internal API (`erp_core.identity`).
- **Runtime check.** Every statement on a `TenantConnection` (always the engine) and every write through `erp_core.data.writes` is checked against the current component; a refused table raises `ComponentAccessError` before anything reaches Postgres. `acting_as(Component.X)` declares the component for a block (tasks started inside inherit it): the worker process runs as `worker`, its job transactions as `engine`, the `erp` CLI as `cli`.
- **CI guard.** `tools/ci/check_component_tables.py` maps every source file to its component (`COMPONENT_CODE`: the first matching path pattern wins; shared kernel and module code is engine code unless listed) and fails when an SQL literal or a `Table(...)` declaration names a table outside that component's declaration. It uses the same SQL folding as the tenant guard, so a table name computed at run time is left to the runtime check. There is no allow-list: changing access means changing the declaration, reviewed like any access rule, or moving the code to the component that owns the table.
- **What moved out of SQL.** The security-definer functions the per-role grants needed are Python now: index management (`ensure_field_index`, `ensure_custom_field_index`, their drop and proposal helpers, the naming rules) is `erp_core.metadata.indexes`, with the same registry check, quota and identifiers; `core.my_pending_invitations` is `erp_core.kernel.invitations`; `core.my_default_company` is a join in `erp_core.db.list_user_tenants`. The functions that read `identity.*` went with the identity data (#362, ADR 0012): the token claims are `erp_core.kernel.claims`, served to the sidecar by the API; the tenant user directory is `erp_core.kernel.directory`; the invitation acceptance checks are `erp_core.kernel.invitations`; user lookup, session listing and revocation and notification recipient addresses go through the sidecar's internal API.

### 6.9 Entities made in the app

A company can make its own entities while the system runs (ADR 0016). No table is created for them, because tenants never change the DDL.

- **Definition:** the JSON form of the same model that modules use (7.3), in `meta.custom_entity` and `meta.custom_entity_version`. A draft can have mistakes; the check names each with its place; applying takes the draft that was checked into use, in one transaction. Older versions can be applied again. What needs code or SQL (checks, ledgers, computed fields, tables of its own) is refused with the reason.
- **Key:** `custom.<Name>`. No module can be called `custom`. The key is unique in one company only, so whatever is found by an entity key (caches, messages, stored answers) needs the company as well.
- **Records:** all in `core.record`, the rows of documents in `core.record_row`, in 32 partitions by company. The values are in `custom`, which is the truth. Fields that lists filter or sort by, links and unique values also have a typed copy in a fixed set of columns, which the write layer fills with every write. The engine decides which fields get one. A copy is used only when all records have it; a worker job fills those of older records, and a nightly job compares them all.
- **Reading:** a compiled entity says what a statement reads from (`CompiledEntity.from_sql`): a table, or a query for the records of one entity in the shared table. The tenant guard (6.4) refuses a statement on the shared tables that does not name the entity.
- **Rights:** `custom.entities` is the right to make entities: administrators have it, and may give it to roles and service accounts. The records of a new entity are seen by administrators only, until its definition names roles.

---

## 7. Metadata System

Metadata is authored **inside modules**: entities and tables as Python classes that only describe (7.3, ADR 0015), views, permissions, workflows and reports as YAML files. It is synced into `meta.*` tables on install or upgrade, layered with tenant customizations, and **compiled** into a single resolved definition per tenant and entity.

### 7.1 Metadata tables (simplified)

```sql
create table meta.entity (
  key            text primary key,          -- 'sales.SalesOrder'
  module         text not null,
  table_name     text not null,             -- 'sales.sales_order'
  label          text not null,
  is_child       boolean default false,
  is_submittable boolean default false,     -- supports docstatus submit/cancel
  naming_rule    jsonb,                     -- {"series": "SO-.YYYY.-.#####"}
  title_field    text,
  search_fields  text[],
  track_changes  boolean default true,
  definition     jsonb not null             -- the full definition as the module ships it
);

create table meta.field (
  entity_key   text references meta.entity(key),
  fieldname    text not null,
  module       text not null,               -- module that defined it (may differ from entity's module)
  fieldtype    text not null,
  label        text not null,
  storage      text not null default 'column', -- 'column' | 'custom' | 'virtual'
  options      jsonb,                       -- select options, link target, precision...
  required     boolean default false,
  read_only    boolean default false,
  unique_field boolean default false,
  default_val  jsonb,
  depends_on   text,                        -- show/hide expression
  permlevel    smallint default 0,          -- field-level permission tier
  in_list_view boolean default false,
  in_filter    boolean default false,
  primary key (entity_key, fieldname)
);

create table meta.view (
  key        text primary key,              -- 'sales.SalesOrder.form'
  entity_key text references meta.entity(key),
  view_type  text not null,                 -- form | list | kanban | calendar | report
  module     text not null,
  layout     jsonb not null                 -- tree of tabs/sections/columns/fields with stable ids
);

create table meta.customization (
  id          uuid primary key default gen_random_uuid(),
  tenant_id   uuid not null,
  target      text not null,                -- entity key, view key, or field path
  kind        text not null,                -- custom_field | property_override | view_patch | ...
  payload     jsonb not null,
  created_by  uuid,
  created_at  timestamptz default now()
);
```

Also: `meta.workflow`, `meta.permission`, `meta.record_rule`, `meta.report`, `meta.print_format`, `meta.patch` (module patches), `meta.installed_module`, `meta.tenant_module`.

### 7.2 Supported field types

| Type                                         | Storage                            | UI widget (default)                     |
| -------------------------------------------- | ---------------------------------- | --------------------------------------- |
| `data` (short text)                          | `text`                             | Input                                   |
| `text`, `long_text`                          | `text`                             | Textarea                                |
| `rich_text`                                  | `text` (sanitized HTML)            | Rich text editor                        |
| `int`                                        | `bigint`                           | Number input                            |
| `decimal`, `currency`, `percent`, `quantity` | `numeric`                          | Number input with formatting            |
| `check`                                      | `boolean`                          | Checkbox / Switch                       |
| `date`, `datetime`, `time`                   | `date`, `timestamptz`, `time`      | Date / time pickers                     |
| `select`                                     | `text`                             | Select                                  |
| `multi_select`                               | `text[]`                           | Multi-select combobox                   |
| `link`                                       | `uuid`, foreign key by 6.3         | Async Combobox (searches target entity) |
| `dynamic_link`                               | `uuid` + entity key column         | Combobox with entity switcher           |
| `table` (child rows)                         | child table                        | Editable data grid                      |
| `attachment`, `image`                        | rows in `core.attachment`          | Upload / preview                        |
| `json`                                       | `jsonb`                            | Code editor                             |
| `computed`                                   | virtual (Python or SQL expression) | Read-only display                       |
| `section`, `tab`, `column`                   | layout only                        | Layout containers                       |

### 7.3 Entity definition (Python)

```python
# modules/sales/src/erp_sales/definitions/sales_order.py
from erp_core.definitions import Currency, Data, Date, Entity, Link, Naming, Rows, Select


class SalesOrder(Entity):
    """What a customer ordered."""

    table = "sales.sales_order"
    submittable = True
    naming = Naming(series="SO-.YYYY.-.#####")
    title_field = "customer"
    search_fields = ["name", "customer"]

    customer = Link("crm.Customer", required=True, in_list_view=True, in_filter=True)
    order_date = Date(required=True, default="today")
    currency_code = Data(required=True)
    items = Rows("sales.SalesOrderItem", required=True)
    # Reports add up per currency (18).
    grand_total = Currency(read_only=True, in_list_view=True, currency_field="currency_code")
    status = Select("Draft", "To Deliver", "To Bill", "Completed", "Cancelled", read_only=True)
```

- **The class is only the way to write it.** It becomes an `EntityDefinition` that holds the JSON of `meta.entity`, without loss in either direction; definitions made in the app use the same model. Its options are declared once, in `erp_core.definitions.options`: for mypy, for the check when it is loaded, and as JSON Schema.
- **It only describes.** A definition file may import nothing but `erp_core.definitions` and its neighbours, and holds no condition and no function. The loader refuses anything else (`erp_core.definitions.purity`), and so does `tools/ci/check_definitions.py`.
- **One loader** (`erp_core.definitions.loader`) serves the sync, the schema compiler, the drift check, the build, the translations and the MCP server. It never imports the module's own package.
- **YAML entities** (`metadata/entities`, `metadata/tables`) still work until the last four modules are converted (crm, invoicing, notifications, purchasing; epic #567). They have the same keys as the JSON, and a module uses one of the two.

### 7.4 View definition (YAML, stable element IDs)

Every layout element has an `id` so other modules and tenants can target it with patches.

```yaml
# modules/sales/metadata/views/sales_order.form.yaml
view: SalesOrder.form
entity: sales.SalesOrder
type: form
layout:
  - tab: { id: tab_details, label: Details }
    children:
      - section: { id: sec_header, columns: 2 }
        children:
          - field: { id: f_customer, field: customer }
          - field: { id: f_order_date, field: order_date }
          - field: { id: f_currency, field: currency_code }
      - section: { id: sec_items, label: Items }
        children:
          - field: { id: f_items, field: items }
      - section: { id: sec_totals, columns: 2 }
        children:
          - field: { id: f_grand_total, field: grand_total }
  - tab: { id: tab_more, label: More Info }
    children:
      - field: { id: f_status, field: status }
```

### 7.5 Metadata compilation

```
Module files ->  meta.* tables  ->  + module patches (dependency order)
                                ->  + tenant customizations (creation order)
                                ->  Compiled definition (per tenant, per entity)
                                ->  Cached in memory, invalidated by NOTIFY
```

- **Compiler output** is a single JSON document per entity containing resolved fields, views, permissions, workflow, and derived artifacts (Pydantic model, SQL column map, Zod-ready schema for the frontend).
- **Cache:** in-process LRU keyed by `(tenant_id, entity_key, metadata_version)`.
- **Invalidation:** any metadata or customization change publishes `meta_changed` with its `{tenant_id, entity_key, module}` scope after its transaction commits: a kernel after-write hook on each compilation input table (`erp_core.kernel.meta_changed`, #361), one merged message per transaction. Every engine and worker process `LISTEN`s and evicts the entry.
- **Frontend:** fetches compiled metadata from `GET /api/v1/meta/{entity}` with an `ETag`, so unchanged metadata costs one 304 response.

---

## 8. Customization Layers

This is the mechanism that makes upgrades safe. Each layer only stores **its own changes**.

| Layer                    | Who                         | Stored in                               | Example                                              |
| ------------------------ | --------------------------- | --------------------------------------- | ---------------------------------------------------- |
| 1. Base                  | Module that owns the entity | Module files → `meta.entity/field/view` | Sales defines SalesOrder                             |
| 2. Module patches        | Other installed modules     | Module files → `meta.patch`             | Loyalty module adds `loyalty_tier` field             |
| 3. Tenant customizations | Tenant admins via UI        | `meta.customization`                    | Tenant renames "Customer" to "Client", hides a field |
| 4. User preferences      | Individual users            | `core.user_view_settings`               | Column order, saved filters                          |

**Resolution order:** 1 → 2 → 3 → 4. Later layers win.

### Customization kinds (admin UI, no code)

| Kind                | What it does                                                                                                 |
| ------------------- | ------------------------------------------------------------------------------------------------------------ |
| `custom_field`      | Adds a field stored in `custom` JSONB                                                                        |
| `property_override` | Changes a property of an existing field (label, required, hidden, default, options, read_only, in_list_view) |
| `view_patch`        | Moves, hides, inserts, or regroups layout elements                                                           |
| `naming_override`   | Changes the naming series                                                                                    |
| `permission_rule`   | Adds or tightens role permissions                                                                            |
| `record_rule`       | Adds row-level visibility rules                                                                              |
| `workflow`          | Assigns or edits a workflow for an entity                                                                    |
| `print_format`      | Custom invoice or document templates                                                                         |
| `report`            | Saved report definitions                                                                                     |
| `automation`        | No-code rules (when X, do Y). Server scripts come later (Section 10.8)                                       |
| `theme`             | Tenant or company theme: overrides of design tokens (colors, radius, shadows) on the base theme (17.7)       |

### Safety rules

- Customizations may **tighten** but never **loosen** a module's constraints. A tenant can make a field required, but cannot make a module's required field optional, because the module's code may depend on it.
- If an upgrade removes a field that a customization targets, the customization is **flagged as orphaned** in the admin UI, not silently deleted.
- A customization that protects something **fails closed**. When a tenant's approval workflow becomes invalid, its documents cannot be submitted, cancelled or moved until an administrator fixes it. A step the module added that the tenant's copy lacks is offered, and blocks nothing. A field lock applies as long as its field exists.

---

## 9. Module System

### 9.1 What a module contains

```
modules/inventory/
  module.yaml                       # manifest
  src/
    erp_inventory/
      __init__.py                   # exports `module` (Module subclass)
      definitions/*.py              # entities, tables, patches of other modules' entities (7.3)
      controllers/
        stock_entry.py
        item.py
      hooks.py                      # hooks on other modules' entities
      api.py                        # extra FastAPI routes
      jobs.py                       # background and scheduled jobs
      services.py                   # public Python API other modules may call
  metadata/
    views/*.yaml
    workflows/*.yaml
    reports/*.yaml
    print_formats/*.html
    roles.yaml
    permissions.yaml
    patches/*.yaml                  # changes to other modules' views
  migrations/
    0001_init.sql
    0002_add_batches.sql
  fixtures/                         # default data (units of measure, item groups)
    uom.yaml
  frontend/
    package.json                    # @justerp/module-inventory
    src/index.ts                    # defineFrontendModule(...)
    src/widgets/
    src/pages/
  tests/
    backend/
    frontend/
```

### 9.2 Manifest

```yaml
# modules/inventory/module.yaml
name: inventory
title: Inventory
version: 1.4.0
license: MIT
python_package: erp_inventory
frontend_package: "@justerp/module-inventory"

depends:
  - core >=1.0,<2.0
  - crm  >=1.2

optional_depends: # integrate only if installed
  - accounting >=1.0

provides:
  entities: [Item, Warehouse, StockEntry, StockEntryItem, StockLedgerEntry, Bin]
  roles: [Stock User, Stock Manager]

trust: first_party # first_party (in-process) | remote
```

### 9.3 Discovery

Modules are standard Python packages registered via **entry points**, so installing a module is `pip install` (or `uv add`) plus an install command.

```toml
# modules/inventory/backend/pyproject.toml
[project]
name = "erp-inventory"
version = "1.4.0"

[project.entry-points."erp.modules"]
inventory = "erp_inventory:module"
```

```python
# core: discovery
from importlib.metadata import entry_points


def discover_modules() -> dict[str, "Module"]:
    return {ep.name: ep.load() for ep in entry_points(group="erp.modules")}
```

A module can live in any git repository and is published as a package; the entry point is how the platform finds it, wherever it came from (9.9).

### 9.4 Module class

```python
# erp_inventory/__init__.py
from erp_core.modules import Module
from . import api, hooks, jobs
from .controllers import item, stock_entry  # importing registers controllers


class InventoryModule(Module):
    name = "inventory"

    def register(self, ctx):
        ctx.routers.add(api.router, prefix="/inventory")
        ctx.hooks.load(hooks)  # @hook decorators
        ctx.jobs.load(jobs)  # @job / @scheduled decorators
        ctx.services.provide("inventory.stock", stock_entry.StockService)

    async def on_install(self, tenant_ctx):
        await tenant_ctx.load_fixtures("fixtures/uom.yaml")

    async def on_upgrade(self, tenant_ctx, from_version: str): ...


module = InventoryModule()
```

### 9.5 Lifecycle

```
discover -> resolve dependencies -> migrate -> sync metadata -> register -> enable per tenant
```

| Step                  | What happens                                                                                                                                              |
| --------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Discover**          | Load entry points, read manifests                                                                                                                         |
| **Resolve**           | Topological sort on `depends`; fail fast on missing modules, version conflicts, or cycles                                                                 |
| **Migrate**           | Run new SQL files in `migrations/` (6.3), tracked in `meta.module_migrations (module, filename, checksum, applied_at)`. Once per database, not per tenant |
| **Sync metadata**     | Upsert the metadata into `meta.*`; mark removed items; bump metadata version; `NOTIFY`                                                                    |
| **Register**          | At process start, in dependency order: controllers, hooks, routers, jobs, services                                                                        |
| **Enable per tenant** | `meta.tenant_module` row; run `on_install` (fixtures, defaults); tenant now sees the module's entities and menus                                          |
| **Disable**           | Hidden from tenant; data kept. Removing schema is a database-level uninstall, allowed only when no tenant has the module enabled (9.7)                    |

**CLI:**

```bash
erp modules list
erp modules install inventory          # migrate + sync (database-wide)
erp tenant enable acme inventory       # enable for one tenant
erp modules upgrade --all
erp metadata compile --check           # validate patches and customizations
```

### 9.6 Versioning rules

- **Semantic versioning.** Breaking changes to a module's public surface (entities, fields, service APIs, slot names, view element IDs) require a major version bump.
- **Element IDs are public API.** Renaming `f_customer` breaks every patch that targets it.
- **Deprecation:** mark fields/services as `deprecated: true` for one major version before removal.
- **Migrations are backward compatible with the previous release (expand, then contract).** During a rolling upgrade the old code keeps serving while the new schema is in place (21, Deployment). A release may add tables, nullable columns, and indexes. Renames, drops, type changes, and new `not null` constraints are split: release N adds the new shape and writes both, release N+1 removes the old one. `erp modules upgrade --check` flags destructive statements that are not marked `-- contract: <previous version>`.

### 9.7 Apps (Odoo-style module management)

The module system follows Odoo's model: everything is a module. Modules that a business user would recognize as a product area are **apps** that admins browse, install, upgrade, and uninstall from the UI. Other modules are **technical** or **bridge** modules that are pulled in automatically.

**Manifest additions:**

```yaml
# modules/inventory/module.yaml (in addition to the fields in 9.2)
application: true # listed as an app in the Apps catalog
category: Operations/Inventory # catalog grouping (Sales, Accounting, Operations/..., Technical)
summary: Stock levels, warehouses, and stock movements
description: README.md # long description rendered in the catalog
icon: static/icon.svg
author: JustERP
website: https://justerp.example/apps/inventory
auto_install: false # true = install when all depends are enabled; or a list of trigger modules
demo:
  - demo/items.yaml # loaded only for tenants created with demo data
```

**Bridge modules (`auto_install`):** glue between two apps lives in its own module and installs itself when its trigger modules are present, like Odoo's `sale_stock`:

```yaml
# modules/sales_inventory/module.yaml
name: sales_inventory
application: false
category: Technical
depends: [sales >=1.0, inventory >=1.0]
auto_install: true # enabled for a tenant as soon as both sales and inventory are
```

This keeps `sales` and `inventory` independent: neither depends on the other, and the integration (delivery notes from sales orders, reserved stock) is optional.

**Module states.** Availability is per database; activation is per tenant.

| Level    | Table                   | States                                                              |
| -------- | ----------------------- | ------------------------------------------------------------------- |
| Database | `meta.installed_module` | `available` → `installed` → `to_upgrade` → `installed`; `to_remove` |
| Tenant   | `meta.tenant_module`    | `disabled` → `enabled`; `disabled` again keeps data                 |

A tenant's data for a module is kept when the module is disabled or uninstalled, and is purged only by the explicit, confirmed action below.

- **Available** means the module's code is present in the running image (in-process) or registered (remote). Only a deployment can make new in-process code available (see 9.8). The UI never downloads or executes code.
- **Installing** (database level: migrations + metadata sync) is a **platform admin** action, run as a job.
- **Enabling** for a tenant is a **tenant admin** action in the Apps UI. It enables missing dependencies first, then any `auto_install` modules whose triggers are now all enabled, then runs `on_install` and fixtures.
- **Disabling** for a tenant is the tenant admin's "uninstall". It previews every dependent module that will also be disabled (including bridge modules), requires confirmation, and keeps all data. Tables and columns are shared by every tenant, so a tenant action never drops schema.
- **Purging tenant data** for a module is a separate tenant admin action on a module that is disabled for that tenant. It is never automatic and has no grace-period timer: nothing is deleted until an admin explicitly confirms it, naming the module. It exports first, then deletes that tenant's rows in the module's tables and its values in patched columns, and it is written to the audit log. Disabling or uninstalling a module never purges.
- **Uninstalling** from the database (dropping the module's tables and patched columns) is a **platform admin** action. It is allowed only when no tenant has the module enabled, and dependent modules must be uninstalled first. It never purges a tenant's data by itself: tables that still hold a tenant's unpurged data are not dropped.

**Apps UI** (admin): a catalog with search and category filters, app cards (icon, summary, version, state), detail pages (description, dependencies, provided entities and roles), and actions (Enable, Upgrade, Disable, Uninstall) that show the dependency impact before running. Purge is a separate, confirmed action, not part of Disable.

### 9.8 Distribution manifest and image build

Users and partners build their own in-process modules. A **distribution manifest** declares which modules (first-party, custom, third-party) make up a deployment, and `erp build` turns it into reproducible container images and deployment files. The modules can come from separate repositories (9.9), and `erp dist init` writes the manifest for you.

```yaml
# justerp.deploy.yaml
apiVersion: justerp/v1
kind: Distribution
name: acme-erp
version: 2026.11.0
platform: ">=0.4,<0.5" # JustERP core version range

modules:
  - name: crm
    source: builtin # shipped in this repository
  - name: sales
    source: builtin
  - name: acme_pricing
    source: { path: ./custom/acme_pricing } # local custom module
  - name: loyalty
    source: { git: https://github.com/acme/erp-loyalty.git, ref: v1.2.0 }
  - name: shipping
    source: { package: erp-shipping==2.0.1, index: https://pypi.acme.internal/simple }

remote_modules: # registered at deploy time (Section 14)
  - url: https://loyalty-cloud.example.com

defaults:
  enabled_for_new_tenants: [crm, sales]

image:
  registry: ghcr.io/acme
  name: acme-erp
  platforms: [linux/amd64, linux/arm64]
```

**`erp build` pipeline:**

```
read manifest -> fetch sources -> validate manifests + resolve dependencies
              -> erp metadata compile --check -> write justerp.lock (resolved versions, commits, hashes)
              -> generate build/Dockerfile.* + build/frontend/modules/index.ts
              -> generate build/docker-compose.yml + build/helm-values.yaml
              -> (optional) docker buildx build --push
```

| Generated artifact   | Contents                                                                                                      |
| -------------------- | ------------------------------------------------------------------------------------------------------------- |
| `Dockerfile.backend` | Multi-stage: `uv` builds wheels for core + every module; one runtime image used by `api`, `worker`, `migrate` |
| `Dockerfile.web`     | Builds the React app with the generated build-time module import list (17.5); served by a static server       |
| `justerp.lock`       | Pinned module versions, git commits, and package hashes, so builds are reproducible                           |
| `docker-compose.yml` | Single-host deployment (Postgres 17, migrate job, auth, api, worker, web, RustFS); external Postgres optional |
| `helm-values.yaml`   | Image tags and module defaults for the Helm chart (21)                                                        |

**Rules:**

- The image **is** the set of available modules. Adding or upgrading an in-process module means changing the manifest and rolling out a new image. This keeps the "no third-party code in-process at runtime" rule (Section 23).
- `erp build` fails on missing dependencies, version conflicts, cycles, a `platform` range that excludes the core version, or patches that do not compile.
- Migrations run once per rollout in the `migrate` job (`erp modules upgrade --all`) before new `api` and `worker` pods take traffic. Old pods keep running against the new schema until they are replaced, which is why migrations must follow the expand/contract rule (9.6).
- Secrets never appear in the manifest; they come from the environment or a secrets manager.

### 9.9 Modules as independent repositories

Any module can live in its own git repository. The monorepo's `modules/` folder is only where first-party modules happen to be developed: a module there and a module in a partner's repository have the same structure, are installed the same way, and are peers.

In Frappe/ERPNext, an app cannot run without a bench that someone assembles by hand: install Frappe, get ERPNext, get the app, create a site, install the app on the site, and set up the database, Redis and process manager. JustERP removes that assembly step. The platform is a set of **published artifacts**, and tooling pulls them and combines them with the modules.

**Published platform artifacts** (versioned together, semver):

| Artifact                                              | Published to                 | Used for                                        |
| ----------------------------------------------------- | ---------------------------- | ----------------------------------------------- |
| `erp-core`, `erp-remote-sdk`, `erp-cli` Python wheels | PyPI or a private index      | Module backends and the `erp` command           |
| `@justerp/engine`, `@justerp/ui` npm packages         | npm                          | Module frontends                                |
| `api`, `worker`, `web` base images (multi-arch)       | Container registry (GHCR)    | Running the platform without building it        |
| Platform migrations and `meta` JSON schemas           | Inside the wheels and images | Compatibility checks against a platform version |

A module repository depends on the platform only through these artifacts, by version range (`platform: ">=0.4,<0.5"` in `module.yaml`). It never needs the JustERP monorepo.

**The backend module API.** A module backend reaches the engine only through the module SDK, `erp_core.sdk` (documents, the engine handle, registries, field validation, errors, the SQL building blocks in `erp_core.sdk.query` and the HTTP helpers in `erp_core.sdk.http`), plus the public `erp_core` modules; its definition files import only `erp_core.definitions` (7.3). The SDK's surface is versioned with semver (`SDK_VERSION`) and documented in the public module-authoring pages. Modules never import the API app (`erp_api`) or a `_private` kernel name; CI enforces both for module sources and tests (`tools/ci/check_module_imports.py`). The API app implements the SDK and advertises it through the `erp.sdk` entry points, so the kernel never imports the app, and `erp_core.testing` provides an in-memory double so most module tests run without a database. Module frontends have the same boundary: they import only `@justerp/engine` and `@justerp/ui`.

**Layout of a module repository** (created by `erp module new`; same as 9.1, plus the dev and CI files):

```
erp-loyalty/
  module.yaml                  # manifest (9.2): name, depends, platform range
  backend/                     # Python package `erp-loyalty` with the erp.modules entry point
  metadata/  migrations/  fixtures/  demo/
  frontend/                    # optional npm package
  tests/                       # backend, frontend, e2e
  justerp.dev.yaml             # optional: dev environment settings (9.10)
  .github/workflows/ci.yml     # generated: runs `erp test`
  .justerp/                    # generated, gitignored: dev stack, lock, caches
```

**Dependencies between repositories.** `depends:` names modules, not repositories. Each name is resolved, in order, from: (1) the first-party modules shipped with the platform, (2) the `source` declared for it in `justerp.dev.yaml` or the distribution manifest (git, path, or package), (3) a **module index**, a plain JSON file of `name -> repository or package` entries served from a URL (the default index lists the first-party and registered community modules, and organizations can add their own). Resolved versions, commits and hashes go in `justerp.lock`.

**A complete deployment from modules, with one command per step:**

```bash
erp dist init acme-erp \
  --module crm --module sales \
  --module github.com/acme/erp-loyalty@v1.2.0 \
  --module github.com/acme/erp-shipping@v2.0.1
erp build        # fetch, resolve, check, lock; generate images, compose file, Helm values (9.8)
erp up           # run the generated stack on one host with Docker (or deploy the Helm chart)
```

`erp dist init` writes the distribution manifest (9.8), adds the transitive dependencies, and picks a platform version that satisfies every module's range. `erp dist add <repo>@<ref>` and `erp dist upgrade` change it later. There is no bench, no per-server setup and no hand-edited configuration: the same manifest and lockfile give the same deployment on a laptop, a VM or Kubernetes.

**Rules:**

- A module version is a git tag. `erp build` records the commit and package hashes in `justerp.lock`.
- Trust does not change (Section 23): in-process modules are code the operator who builds the image has chosen. `erp build` prints each module's source and what it asks for (migrations, hooks on other modules' entities, routes, scopes) for review. Untrusted code stays in remote modules.
- A module may depend only on another module's public surface (9.6), never on its repository layout.

### 9.10 Module development environment (`erp dev`, `erp test`)

To develop or test a module, **the only thing in the directory is the module**. Everything else is generated, and the JustERP monorepo is never touched.

```bash
cd erp-loyalty
erp dev              # Docker: a complete stack with this module installed and live
erp dev --local      # no Docker for the app: uv and pnpm processes, Postgres in Docker
erp test             # run the module's tests against an ephemeral stack
erp test --watch
erp dev down         # stop;  erp dev reset  # wipe data and start clean
erp doctor           # check what is missing (Docker, uv, Node/pnpm)
```

What `erp dev` does:

1. Reads `module.yaml` (name, `depends`, platform range) and the optional `justerp.dev.yaml`.
2. Picks the platform version (the newest in the range, or the one pinned in `.justerp/lock`) and fetches the modules this one depends on (9.9). First-party modules come with the platform images.
3. Generates `.justerp/` from the published artifacts: a compose file, env, plain Postgres 17, RustFS, and the API, worker, auth sidecar and web containers. In `--local` mode it creates a venv with the pinned wheels and a pnpm workspace that links the module's `frontend/`.
4. Starts the stack, applies the platform migrations, installs the dependencies and the module (migrate and metadata sync), creates a demo tenant with one demo user per role the module defines and the module's demo data, and enables the module for it.
5. Prints the URLs and a test login.
6. Watches the module directory: Python changes reload the API and worker, changes to definitions and metadata YAML resync and recompile the metadata, new migrations are applied (`erp modules upgrade`), and frontend changes hot-reload through Vite with the module linked in.

```yaml
# justerp.dev.yaml (optional)
platform: "0.4.2" # pin; default: newest compatible
modules: # extra modules for the dev environment, besides `depends`
  - crm
  - { name: shipping, source: { git: https://github.com/acme/erp-shipping.git, ref: main } }
  - { name: acme_pricing, source: { path: ../erp-pricing } } # sibling checkout, mounted live
tenants:
  - { slug: demo, demo_data: true }
```

`erp test` uses the same generated stack in ephemeral mode (a fresh database, removed afterwards) and runs:

- manifest and metadata validation: `erp metadata compile --check`, patch references, tightening-only rules;
- backend tests with the `erp_core.testing` pytest plugin that ships with `erp-core`: a test tenant, a user per role, transaction rollback per test, entity factories, and capture of events and jobs;
- frontend tests with the engine's test utilities, and optional Playwright end-to-end tests against the running dev stack;
- contract tests: events and API against the module's declared surface, and a compatibility run against the lowest and the highest platform version in its declared range.

`erp module new` adds a CI workflow that runs `erp test` (with a matrix over platform versions), so a module repository's CI needs no JustERP checkout either.

The same commands work inside the monorepo (`cd modules/crm && erp dev`). Platform contributors can add `--platform-from-source` to run the stack from the checkout instead of the published artifacts. The dev environment uses well-known development keys and passwords and is never a production setup; `erp build` is the production path.

---

### 9.11 The kernel (`core`) and optional modules

Directive: `core` is **not a module**. It is the registry: the platform itself, always present, responsible for loading modules and for the few essential facilities every deployment needs. **Everything else is a module**, first-party or not, and no module is special.

**What the kernel (`core`) is.** The platform packages (`erp-core`, `apps/api`, `apps/worker`, `apps/web`) plus the platform migrations. It owns:

- identity and sign-in (the BetterAuth sidecar, SSO later), tenancy, users, invitations, sessions and per-user settings;
- roles, role and module profiles, permissions, User Permissions, document sharing and the permission inspector;
- the metadata engine, customization layers and the compiled-metadata cache; themes; singleton settings; audit; comments and the activity timeline;
- attachments as a field type with a storage layer (the S3 endpoint is deployment configuration; without it the feature reports itself unavailable, 9.12);
- the view renderers (list, form, kanban, calendar) and the web shell;
- the module system itself: discovery, loading, dependency and feature resolution, the Apps catalog, the Platform API and module install, upgrade and uninstall jobs;
- jobs, the outbox and events; the API conventions (problem+json, idempotency, rate limits, ETag, the OpenAPI contract).

The kernel's own entities (Company, Comment, UserViewSettings, ...) live in the `core` schema, are defined in `erp_core.kernel.definitions`, and have no manifest; its other tables are defined in `erp_core.kernel.schema` (6.3). They cannot be enabled, disabled or uninstalled, and `core` is never listed in `modules:` of a distribution or counted among the installed modules. Every module may rely on the kernel; the kernel never imports, mentions or requires a module.

**What is a module.** Webhooks, notifications, import and export, configuration as code, reporting, printing, integrations and the business applications (CRM, sales, inventory, accounting, HR, ...) are modules, as is shared master data (Currency, UOM, Country in a `masterdata` module).

- **The build is the switch.** A distribution (9.13) lists the modules a deployment wants. A module that is not listed is not fetched, not copied into the images, not installed or migrated, not loaded by the API or the worker, not bundled into the web app, and absent from navigation, the OpenAPI documents, the CLI and the sample data. Dependencies are added automatically; excluding a module excludes whatever hard-depends on it.
- **Strict absence.** A module's tables, functions and seed data live in its own migrations (schema `<module>`), never in the platform migrations. A build without the module contains none of its tables, routes, jobs, event handlers, entities, navigation entries, OpenAPI paths or UI code.
- **API paths.** Module routes mount under `/api/v1/m/{module}/` by default. A manifest may declare a stable top-level prefix (`api_prefix: /api/v1/webhooks`); the build checks it against the kernel's routes and every other module's prefix and fails on a collision.
- **OpenAPI contract.** The committed snapshot and the breaking-change gate cover the kernel API; each module with an `api_prefix` or routes has its own snapshot and version, so excluding a module cannot break the kernel contract.
- **Configurable everywhere.** The manifest is the source of truth; `erp build --distribution NAME --modules a,b --without x` overrides it for one build, and `erp dev --modules a,b` selects what a development stack loads. Per-tenant enablement (9.7) stays a second, runtime switch within what the build contains.
- **No back doors.** A module reaches another module only through its declared dependencies and features (entities, services, hooks, slots, 9.12). The kernel's code and tests never reference a module (they use scratch entities). A bridge module (`auto_install`) connects two optional modules without coupling them.
- **Another module's data goes through its services.** A module's sources never import another module's package and never query another module's schema: the owner declares a feature in `provides.features` and registers a service under the same id (`masterdata.currency`, `accounting.accounts`, `inventory.items`, `sales.invoice_sources`, ...), and callers keep their `uses` fallback. Data that reaches a user is read with the document operations and the caller's permissions, so record rules and field permissions apply; a service is for internal reads (posting, validation, totals, locks) and says so. Services take many ids per call so hot paths such as invoice posting stay one query per step. CI enforces both rules (`tools/ci/check_module_imports.py`, `tools/ci/check_module_sql.py`, issue #348).
- **Proof.** CI builds and boots the `minimal` distribution and checks that no code, migration, table, entity, route or UI of any module is present, and builds `standard` too.

### 9.12 Feature dependencies and graceful degradation

Modules depend on each other in two ways. A **hard dependency** (`depends`) means the module cannot work without the other module: the build adds it, or fails if it cannot. A **feature dependency** means the module works without it but some of its functionality does not: the system detects this and degrades instead of failing. The kind also decides the database: a link field to a hard dependency (or the kernel) is a foreign key, a link to a feature provider is validated in code only, and a link to any other module fails the build (6.3, ADR 0013).

- **Providing.** A module (or the kernel) declares the features it offers in its manifest: `provides.features: [notifications.send, import.csv]`. A feature id is `<owner>.<capability>`; the kernel provides its own (`attachments.upload`, `views.kanban`, ...).
- **Using.** A module declares what it would like to use: `uses: [{ feature: notifications.send, fallback: skip }]`, where `fallback` is `skip`, `log` or `error` (what a call does when the feature is unavailable; `error` marks a hard requirement of that code path and fails the build report, not the process). `optional_depends` (modules) stays the loading-order hint.
- **Availability** is computed, not assumed: a feature is available when its provider is in the build, enabled for the tenant, and its own `available_when` checks pass (for example a configured SMTP host or S3 endpoint). The result is cached per process and per tenant and refreshed when the module or configuration changes.
- **Runtime API.** Backend: `ctx.features.available("id")`, `ctx.features.call("id", ..., fallback=...)` and `ctx.services.optional(name)`, which never raise for an absent provider. Frontend: `useFeature("id")` and `<IfFeature id="...">`, fed by `GET /api/v1/meta/features`. Slots only receive contributions from modules that are present; kernel pages render without them. A button, menu entry or route whose feature is unavailable is hidden, not shown broken.
- **Reporting.** `erp modules check` and `erp build` print a degradation report: each module's unmet `uses`, what the fallback does, and which modules to add. `--strict-features` turns any unmet `uses` into an error; the default only reports.
- **Testing.** A module with `uses` is tested twice in CI, with and without its optional providers; the platform tests use scratch providers.

### 9.13 Distributions

A distribution is the set of modules built into one deployment. **Named distributions** live in `distributions/<name>.yaml` and are selected with `--distribution`: `minimal` (kernel only), `standard` (the kernel plus the first-party optional facilities: master data, exchange rates, labels, notifications, webhooks, import and export, configuration as code) and `crm` (`standard` plus CRM). A deployment's `justerp.deploy.yaml` can `extends:` a named distribution and then add `modules:`, and every command also accepts an explicit list: `erp build --distribution standard --modules crm,quality --without webhooks`. Resolution order: the named distribution, then `modules:` of the deploy file, then `--modules`, then `--without`; dependencies are added last and a conflict is an error. The kernel is never listed.

### 9.14 API reference UI

The API serves **ReDoc**, not Swagger UI, at `/docs` (self-hosted bundle, no CDN, MIT license) for the deployment's static document and the per-tenant document; the Docusaurus API reference stays generated from the same OpenAPI document.

### 9.15 Delivery models: self-hosted and the hosted service

Directive: JustERP is delivered in two ways from **one codebase and the same images**. Both are first-class, and neither may be weakened to serve the other.

**Self-hosted: easy by design.** Anyone can run it on their own infrastructure.

- A working system from a fresh machine in a few commands: a documented quick start on the `standard` distribution with one Compose file (Helm for Kubernetes). No account anywhere, no external service required, no CDN, no phone-home.
- Sensible defaults and a small, validated configuration (environment variables with an example file). Bring your own Postgres 17 (only `pgcrypto` is needed) or use the bundled one. S3, SMTP and other external services are optional: the features that need them report themselves unavailable (9.12) instead of failing.
- Upgrade by pulling a newer image; migrations are forward-only and run as a job. Backup and restore are documented, and a health check says what is wrong.
- A self-hosted install is the multi-tenant system with one tenant (more are allowed). It chooses its modules at build time (9.13) and may add trusted modules at runtime (below).
- CI proves the quick start: boot the `standard` distribution from the Compose file and run a smoke test.

**Hosted service, operated by the maintainer for everyone.** The same platform as a multi-tenant SaaS.

- Self-service tenant sign-up and provisioning; tenant lifecycle (create, suspend, export, delete) with per-tenant data export and erasure; plans and quotas (users, storage, API rate, job concurrency) with metering hooks; a platform-admin operator console on the Platform API, separate from tenant administration; the optional dedicated tier (5).
- Tenants cannot affect each other: tenant-scoped storage prefixes, queues, caches, logs and metrics, per-tenant rate limits and job concurrency, and every statement scoped by tenant in the engine, proven at runtime and in CI (5, 6.4).
- Customers enable modules for themselves at runtime from a catalog (per-tenant enablement, 9.7), and **modules are installed at runtime**: the operator adds or upgrades a module without rebuilding the platform image.
- Hosted-only concerns (sign-up, plans, billing, the operator console UI) are optional modules of their own, absent from self-hosted builds (strict absence, 9.11). The hosted service is the platform plus a distribution plus operations configuration, never a fork.

**Two switches for modules.** The **build** decides what a process can load (9.8, 9.13); the **runtime** decides what is installed in the database and enabled for each tenant (9.7). The hosted service needs the runtime switch to grow without a rebuild:

1. **Artifact.** A module is a versioned, signed package (Python distribution, manifest, migrations, built frontend bundle) held in a module store. The format is decided in section 27.
2. **Install, upgrade, uninstall** are Platform API jobs (they exist): validate the manifest and the dependency and feature resolution against the running platform version, run the module's migrations (forward-only, idempotent, short lock timeouts, online-safe), and register it in `meta.installed_module`. Installing enables nothing for any tenant. Uninstall keeps tenant data; only the explicit, confirmed purge of 9.7 removes it. The job also resolves what the module needs to run: third-party Python libraries live in each module's own `pyproject.toml`, and `erp build` installs the full locked closure (transitives included, pinned with hashes) for selected modules only; Debian system libraries are declared in `system_dependencies` and installed by the image build for selected modules only. At runtime the job installs missing Python requirements into a per-module directory on a module store shared by every API and worker replica (`$JUSTERP_MODULE_STORE`, a persistent volume), while system libraries cannot be installed at runtime — the preview and the job validate them and refuse with a precise message otherwise. A module distribution that declares `erp.sdk` entry points is refused at install and build time: that group belongs to the engine (`erp-api`), which provides the module SDK backend, and the API and worker also refuse at startup any other distribution declaring it (9.9).
3. **Activation.** API and worker replicas pick up new or changed modules through a rolling reload (the registry change is signalled with NOTIFY, replicas drain and reload, no downtime), and the web app loads a module's frontend bundle at runtime instead of from the build. A module becomes visible to tenants once the operator marks it available, and active for a tenant when that tenant enables it.
4. **Compatibility.** A module declares the platform range it supports and installs outside it are refused. During a rollout replicas run different module sets, so migrations are additive first (expand, then contract) and every request path must tolerate a module that is installed but not yet loaded.

**Licensing.** The kernel and every first-party module are open source under the repository's MIT License, and the hosted service runs the same code with no private modules (ADR 0010, `apps/docs/internal/adr/0010-open-core-licensing.md`). Licensing of third-party modules and of the remote module SDK is not decided here.

**Trust boundary.** In-process modules run with the platform's privileges and can read every tenant's rows. On the hosted service only first-party or vetted, signed modules are installed in-process. Customer-written and third-party code runs out of process as remote modules with a scoped service principal (14) or in the script sandbox (10.8), never in the shared API and worker processes. A self-hosting operator may install whatever they choose; the trust level is theirs.

**What this asks of every change.** Nothing in the kernel or a module assumes a single tenant, a build-time-only module set, or a particular host. Per-tenant state is always tenant-scoped. Module installs and upgrades are re-runnable jobs. No feature depends on a hosted-only service, and none depends on being self-hosted. Both the quick-start smoke test and the multi-tenant isolation tests stay green.

## 10. Extension Mechanisms

Ten ways a module can extend the system, from least to most powerful. **Prefer the least powerful mechanism that solves the problem.**

| #     | Mechanism            | Use it to                                | Runs where              |
| ----- | -------------------- | ---------------------------------------- | ----------------------- |
| 10.1  | Entity patches       | Add fields to another module's entity    | Metadata                |
| 10.2  | View patches         | Change another module's forms and lists  | Metadata                |
| 10.3  | Lifecycle hooks      | React to document events                 | Backend, in transaction |
| 10.4  | Controller mixins    | Override or extend entity business logic | Backend, in transaction |
| 10.5  | Async event handlers | Side effects after commit                | Worker                  |
| 10.6  | API routers          | Add custom endpoints                     | Backend                 |
| 10.7  | Service registry     | Expose or replace Python services        | Backend                 |
| 10.8  | Server scripts       | Tenant-authored logic without deploys    | Sandbox (later phase)   |
| 10.9  | Frontend extensions  | Widgets, slots, pages, actions           | Browser                 |
| 10.10 | Remote modules       | Isolated extensions in separate services | Separate FastAPI app    |

### 10.1 Entity patches

```python
# modules/loyalty/src/erp_loyalty/definitions/customer.py
class LoyalCustomer(EntityPatch):
    target = "crm.Customer"

    loyalty_tier = Select("Bronze", "Silver", "Gold", default="Bronze", in_list_view=True)
    email = Change(required=True)  # tightening only
```

Patched fields from modules are **real columns**, added by the patching module's migration. `erp db revision` prints the statements and `erp db check` compares the column with the patch:

```sql
-- modules/loyalty/migrations/0001_init.sql
ALTER TABLE crm.customer ADD COLUMN loyalty_tier TEXT DEFAULT 'Bronze' NOT NULL;
ALTER TABLE crm.customer ADD CONSTRAINT ck_customer_loyalty_tier CHECK (loyalty_tier IN ('Bronze', 'Silver', 'Gold'));
```

The column is owned by the `loyalty` module (`meta.field.module = 'loyalty'`), so disabling Loyalty for a tenant hides it, and uninstalling Loyalty from the database (only possible once no tenant has it enabled, see 9.7) drops it.

### 10.2 View patches

```yaml
# modules/loyalty/metadata/patches/customer_form.yaml
target: crm.Customer.form
operations:
  - op: insert_after
    ref: f_email
    element: { field: { id: f_loyalty_tier, field: loyalty_tier } }

  - op: insert_into
    ref: tab_details
    position: end
    element:
      section:
        id: sec_loyalty
        label: Loyalty
        children:
          - field: { id: f_loyalty_points, field: loyalty_points }

  - op: set_props
    ref: sec_contact
    props: { collapsible: true }

  - op: hide
    ref: f_fax
```

**Supported ops:** `insert_before`, `insert_after`, `insert_into`, `move`, `replace`, `hide`, `remove`, `set_props`. Tenant view customizations use the same format, so one patch engine serves both.

### 10.3 Lifecycle hooks

Hooks let a module react to **another module's** entity without touching its controller.

**Events (in order for a create + submit):**

```
before_validate -> validate -> lock_sources -> before_insert -> [INSERT] -> after_insert
before_transition (every workflow step, before its condition)
before_submit -> on_submit
before_cancel -> on_cancel
before_update -> [UPDATE] -> after_update
before_delete -> [DELETE] -> after_delete
```

```python
# erp_loyalty/hooks.py
from erp_core.hooks import hook
from erp_core.errors import ValidationError


@hook("sales.SalesOrder", "validate")
async def block_low_tier_large_orders(doc, ctx):
    customer = await ctx.get("crm.Customer", doc.customer)
    if customer.loyalty_tier == "Bronze" and doc.grand_total > 50_000:
        raise ValidationError("Bronze customers need approval above 50,000.")


@hook("sales.SalesInvoice", "on_submit", priority=50)
async def award_points(doc, ctx):
    points = int(doc.grand_total // 100)
    await ctx.insert(
        "loyalty.PointEntry",
        {
            "customer": doc.customer,
            "points": points,
            "source": doc.name,
        },
    )
```

**Rules:**

- Sync hooks run **inside the document's transaction**. Raising an error rolls everything back.
- `priority` controls order (lower runs first). Ties break by module dependency order.
- Sync hooks must be fast (target under 50 ms). Anything slow belongs in an async handler (10.5).
- Hooks receive a `ctx` with tenant, user, permission-aware data access, and `ctx.sudo()` for explicit privileged access (audited).

### 10.4 Controller mixins (Odoo-style inheritance)

Each entity has one **controller class** built at startup by composing mixins from every module that extends it, in dependency order. Modules call `super()` to chain behavior, just like Odoo's `_inherit`.

```python
# erp_sales/controllers/sales_order.py  (owning module)
from erp_core.controllers import Controller, controller


@controller("sales.SalesOrder")
class SalesOrder(Controller):
    async def validate(self):
        await super().validate()
        self.compute_totals()

    def compute_totals(self):
        self.doc.grand_total = sum(i.qty * i.rate for i in self.doc.items)

    async def on_submit(self):
        await super().on_submit()
        self.doc.status = "To Deliver"
```

```python
# erp_discounts/controllers/sales_order.py  (extending module)
from erp_core.controllers import extends


@extends("sales.SalesOrder")
class SalesOrderDiscount:
    def compute_totals(self):
        super().compute_totals()
        if self.doc.custom.get("discount_pct"):
            self.doc.grand_total *= 1 - self.doc.custom["discount_pct"] / 100
```

**How composition works:**

```python
# erp_core/controllers/registry.py (simplified)
def build_controller(entity_key: str) -> type:
    base = _owners[entity_key]  # SalesOrder
    mixins = _extensions[entity_key]  # ordered by module dependency
    # Last-loaded mixin first in the MRO, so it wraps everything below it.
    bases = tuple(reversed(mixins)) + (base,)
    return type(f"{entity_key}Controller", bases, {})
```

**Hooks vs mixins:** use **hooks** to add behavior at a lifecycle point; use **mixins** to change how an existing method works (override a calculation, alter defaults).

### 10.5 Async event handlers

Run after commit, in a worker, with retries. Use for emails, webhooks, syncing to external systems, recalculations.

```python
from erp_core.events import on_event


@on_event("sales.SalesOrder.submitted", retries=5, backoff="exponential")
async def notify_warehouse(event, ctx):
    order = await ctx.get("sales.SalesOrder", event.document_id)
    await ctx.notify(role="Stock User", template="new_order_to_pick", doc=order)
```

Handlers must be **idempotent** (delivery is at least once). Each event carries a unique `event_id` for deduplication.

### 10.6 API routers

For endpoints that do not fit the generic resource API (dashboards, wizards, integrations).

```python
# erp_inventory/api.py
from fastapi import APIRouter, Depends
from erp_core.deps import RequestContext, require_permission

router = APIRouter(tags=["inventory"])


@router.get("/stock-balance/{item_id}")
async def stock_balance(
    item_id: str,
    ctx: RequestContext = Depends(require_permission("inventory.Bin", "read")),
):
    return await ctx.services.get("inventory.stock").balance(item_id)
```

Mounted at `/api/v1/m/inventory/stock-balance/{item_id}`. The context dependency applies auth, tenant, and transaction setup, identical to generic endpoints.

### 10.7 Service registry

Modules expose public Python services and may **replace** another module's service (for example, a custom pricing engine).

```python
ctx.services.provide("sales.pricing", DefaultPricing)  # in sales
ctx.services.override("sales.pricing", ContractPricing)  # in contracts module
```

`override` requires a declared dependency on the module that provides the service, and the replacement must subclass or implement the same protocol (checked at startup).

### 10.8 Server scripts (later phase)

Tenant-authored logic (like ERPNext Server Scripts) without deployments.

- **Phase 1:** no-code **automation rules** only (condition builder + fixed actions: set field, create document, send notification, call webhook).
- **Phase 2:** sandboxed scripts in a **separate runtime**, a **restricted WebAssembly runtime** (decided, ADR 0009, `apps/docs/internal/adr/0009-wasm-script-sandbox.md`; not a JavaScript isolate service), with CPU/memory/time limits, no network or file access, and a narrow API (`get`, `insert`, `update`, `throw`). The Wasm engine and how tenants author scripts are still open.
- **Never** run tenant Python with `exec` inside the engine process. Python cannot be sandboxed safely in-process.

### 10.9 Frontend extensions

See Section 17.4.

### 10.10 Remote modules

See Section 14.

---

## 11. Request Lifecycle

### Create a document: `POST /api/v1/resource/sales.SalesOrder`

```
 1. Middleware     Verify JWT (auth sidecar JWKS), resolve user, tenant, roles
 2. Transaction    BEGIN; audit actor (Python context); tx.connection scoped to the tenant
 3. Metadata       Load compiled definition (cache hit in most cases)
 4. Permission     Check role permission: create on sales.SalesOrder
 5. Field filter   Drop fields the user cannot write (permlevel); reject unknown fields
 6. Parse          Validate payload with the generated Pydantic model (types, required, options)
 7. Defaults       Apply field defaults and customization defaults
 8. Controller     before_validate -> validate (owner + mixins), plus registered hooks
 9. Links          Verify link targets exist and are visible to the user
10. Controller     lock_sources (hooks only: locks what the rows refer to), before_insert
11. Naming         Allocate name from naming series (row-locked counter), after every lock a hook takes
12. Write          INSERT parent + child rows (tenant_id from the request; composite keys apply)
13. Controller     after_insert
14. Audit          The audit hook records the change (same transaction)
15. Outbox         Insert event 'sales.SalesOrder.created' (same transaction)
16. Serialize      Build the response body with read permissions applied
17. Commit         COMMIT (all or nothing), then send the recorded messages
18. After commit   Release the connection; run registered after_commit callbacks
19. Respond        Send 201 + document
```

**The response starts only after the commit.** Every endpoint takes the request transaction as `erp_core.deps.TransactionContext`, which declares it with FastAPI's `scope="function"`: it ends when the endpoint returns. FastAPI's default scope would commit after the response was sent, so a failed commit would be reported as success (issue #409).

- **A failed commit is the request's error:** `500` problem+json without details, or the retryable `409` for a deadlock or serialization failure. An `Idempotency-Key` is stored in the same transaction, so a rolled-back save leaves no stored success and the same key can be retried. If the connection drops while the commit runs, the client gets a `500` although the save may have gone through; only a retry with the same key tells.
- **A swallowed database error fails the commit.** Postgres answers the `COMMIT` of an aborted transaction with `ROLLBACK`, not with an error. Every connection the product opens is a `CheckedConnection`, which raises `TransactionRolledBackError` then: the request answers `500`, the job is retried, the CLI command fails. Code that expects a statement to fail runs it in a savepoint (`async with connection.transaction():`).
- **After the commit nothing fails the request:** errors from publishing, from releasing the connection and from callbacks are logged. The client waits for them, so callbacks must be short; longer work goes to the queue.
- **A client that disconnects does not stop its request:** it still commits or rolls back as a whole. A cancelled task (server shutdown) rolls back before the commit; once the `COMMIT` is running, it finishes and publishes first. The same holds for `publishing_transaction` (platform API, module lifecycle, CLI) and for worker jobs, whose message is then archived so the job does not run again.
- **Work outside the database that follows a commit** uses `settled_transaction`: it asks Postgres what became of a commit whose connection broke. Tenant creation deletes the new sign-in account only when the tenant is certainly not there.
- **A streamed body or background task cannot use the request transaction,** which has ended by then. An endpoint either reads what it needs before it returns, or streams without `TransactionContext` and opens a short transaction of its own first, like the realtime stream (§17.3).
- **Guards,** run for every Python or module change (the `tenant-sql` CI job): `apps/api/tests/test_dependency_scope.py` walks every route of the app with all modules installed. It fails on a `yield` dependency without `scope="function"` and on an endpoint that takes the transaction and streams or uses a background task. `packages/erp-core/tests/test_connection_class.py` fails on a connection that does not check its commits.

### Update: optimistic locking

The client sends the `version` it loaded. The update statement includes `WHERE id = :id AND version = :version` and increments `version`. Zero rows updated means someone else saved first: return **409 Conflict** with the latest version so the UI can show a merge prompt.

### Emptying a field

A field that is not sent stays; `null` empties it, on documents, settings and rows, for every field type (`erp_api/resource/emptying.py`, issue #449). The default does not come back. A required field answers `422` with its label. A column that is `NOT NULL` because its field has a default stores the empty value of its type if that is the default (0, off, no text); otherwise it is refused too, on a document only after the hooks, since one may fill it. The compiled metadata marks such a field `needs_value`, so the form shows it like a required one. Hooks tell "emptied" from "not sent" by `ctx.emptied_fields`.

### Submit / cancel

- An entity with an approval workflow has no plain submit, and no plain cancel if the workflow cancels: its transitions do both (section 16).
- **Submit** sets `docstatus = 1` and makes the document immutable (except fields marked `allow_on_submit`). Ledger postings happen in `on_submit`.
- **Cancel** sets `docstatus = 2` and posts **reversing** ledger entries. Submitted documents are never edited or deleted, only cancelled and amended (`SO-2026-00042-1`).
- **Amend** copies the cancelled original's writable fields and rows into a new draft and runs the create hooks. A hook's default fills only a field the new document has no value for: `ctx.provided_fields` names those it has, entered on a create or copied by an amendment, child tables included. Never test what the request merely left out. Server-managed header values start over; a hook that needs the original's, or must know a value was copied, reads `ctx.amended_from` (issue #436).

---

## 12. Generic API

One set of endpoints works for every entity, including ones added by modules and tenants.

| Method   | Path                                              | Purpose                                                           |
| -------- | ------------------------------------------------- | ----------------------------------------------------------------- |
| `GET`    | `/api/v1/resource/{entity}`                       | List with `filters`, `fields`, `order_by`, `limit`, `cursor`      |
| `GET`    | `/api/v1/resource/{entity}/{id}`                  | Get one document (with child tables)                              |
| `POST`   | `/api/v1/resource/{entity}`                       | Create                                                            |
| `PATCH`  | `/api/v1/resource/{entity}/{id}`                  | Update (requires `version`)                                       |
| `DELETE` | `/api/v1/resource/{entity}/{id}`                  | Delete (drafts only) or soft delete                               |
| `POST`   | `/api/v1/resource/{entity}/{id}/actions/{action}` | `submit`, `cancel`, `amend`, workflow transitions, module actions |
| `GET`    | `/api/v1/resource/{entity}/search?q=`             | Link field autocomplete                                           |
| `POST`   | `/api/v1/resource/{entity}/bulk`                  | Bulk create/update (job for large sets)                           |
| `GET`    | `/api/v1/meta/{entity}`                           | Compiled metadata for the UI (ETag)                               |
| `GET`    | `/api/v1/meta/{entity}/views/{view_type}`         | Compiled view layout                                              |
| `GET`    | `/api/v1/meta/navigation`                         | Menus/workspaces for enabled modules                              |
| `POST`   | `/api/v1/reports/{report}/run`                    | Run a report                                                      |
| `POST`   | `/api/v1/import/{entity}`                         | Start CSV/XLSX import job                                         |
| `GET`    | `/api/v1/export/{entity}`                         | Start export job                                                  |
| `*`      | `/api/v1/m/{module}/...`                          | Module custom routes                                              |
| `GET`    | `/openapi.json`                                   | Generated per tenant, includes custom fields                      |

### Versioning

The API stays on `/api/v1`, with **no stability promise until the app is used in production**: a breaking change is made in place on `v1`, recorded in the OpenAPI changelog with the document version bump the CI diff requires, and does not add `/api/v2` or a date-based scheme. The deprecation rules of the public API conventions apply once there is a production deployment to protect; until then they are intent, not a promise.

### Filter DSL

JSON filters, compiled to parameterized SQL. Field names are **whitelisted from metadata**, so user input never becomes raw SQL.

```json
{
  "and": [
    { "field": "status", "op": "in", "value": ["To Deliver", "To Bill"] },
    { "field": "grand_total", "op": ">=", "value": 1000 },
    { "field": "customer.loyalty_tier", "op": "=", "value": "Gold" },
    { "field": "custom.delivery_window", "op": "=", "value": "morning" }
  ]
}
```

- **Operators:** `=`, `!=`, `<`, `<=`, `>`, `>=`, `in`, `not_in`, `like`, `is_null`, `between`, `descendant_of` (tree entities).
- **Dot paths** follow link fields (one or two levels) with automatic joins.
- **Pagination:** keyset cursors on `(sort_field, id)` for large lists; offset allowed for small ones.
- **Order:** by last change, newest first, unless `order_by` names a field. Rows without a value come last in both directions, ties are ordered by `id`. Every entity's default list reads its rows in that order from an index, whatever the size of the tenant (ADR 0006).

---

## 13. Events, Jobs, and Integrations

### 13.1 Transactional outbox

Every document change writes an event row **in the same transaction**, so events are never lost and never sent for rolled-back changes.

```sql
create table events.outbox (
  id           uuid primary key default core.uuid_v7(),  -- event_id, used for idempotency
  tenant_id    uuid not null,
  event_type   text not null,                 -- 'sales.SalesOrder.submitted'
  entity_key   text,                          -- null for custom events (ctx.emit)
  document_id  uuid,
  payload      jsonb not null,                -- changed fields, docstatus, actor
  records      text[] not null default '{}',  -- whose values the payload holds, 'crm.Lead:<id>'
  created_at   timestamptz default now(),
  dispatched_at timestamptz,
  emptied_at   timestamptz                    -- the payload went with an anonymization
);
```

A **dispatcher** in the worker moves outbox rows into the queue transport (one queue per consumer type) using `SELECT ... FOR UPDATE SKIP LOCKED`, then marks them dispatched. A message only names the event. The worker reads the payload from the outbox when it runs the handlers, so no value of a record gets into the queues or their archives.

**Copies of records (#568).** Events, webhook deliveries, notifications, emails and the stored answers of repeatable requests hold copies of records. Each such table names the records in the column `records` and says in code which of its columns hold the copy (`keeps_copies`, `erp_core.kernel.record_copies`). `forget_copies` empties those columns in every row that names an anonymized record; the row stays, with `emptied_at`. `core.tenant_erasures` counts the anonymizations of a tenant, and only they lock that row. A request or a handler that read a record before an anonymization and stores its copy after it notices the new count: the request keeps no answer, and the handler is undone and runs again. Nobody waits for a running anonymization.

### 13.2 Standard event types

`{entity}.created`, `.updated`, `.submitted`, `.cancelled`, `.deleted`, `.workflow.{state}`, plus custom events modules emit with `ctx.emit("inventory.stock.below_reorder", {...})`.

### 13.3 Background jobs

```python
from erp_core.jobs import job, scheduled


@job(queue="default", timeout=600)
async def rebuild_stock_balances(ctx, warehouse_id: str): ...


@scheduled(cron="0 2 * * *")  # ticked by the worker's scheduler, executed by the worker
async def nightly_reorder_check(ctx): ...
```

- **Queues:** `default`, `long` (prints and the fetching of exchange rates), `events`, `webhooks`, operated by `erp_core.queue` (§6.7) over one plain table pair per queue. A worker serves all of them unless `WORKER_QUEUES` names some; a minute after its start it logs which queues hold work that no worker takes.
- **One at a time, or shared places:** a worker runs the messages of a queue one after the other, for all tenants together, so slow work on `default` holds up everybody. `long` and `webhooks` are shared out instead (`erp_worker.places`, `erp_core.queue.claim_in_turn`):
  - In the whole installation a tenant has one job of each name running. The next job belongs to a tenant with nothing of that kind running, then to the one whose last start is longest ago (`queue.turns`), then it is the oldest. A kind is what shares places, bulk jobs or the others, so a running batch holds back none of the tenant's single prints. All of this is in tables, read under a row lock of the queue, so it holds between workers and after a crash; a dead worker's jobs count as running until their lease ends.
  - Each worker runs up to `CHILD_PROCESSES` jobs of `long` and three deliveries of `webhooks`. On `long`, bulk jobs (`@job(bulk=True)`, and scheduled ones) leave one place free for jobs somebody waits for, and the other way round. With one place there is nothing to leave free.
  - A job with `transaction=False` mostly waits for another server: it needs no place, and one of them runs beside the others.
  - Today prints and batches share the places; fetching exchange rates needs none. Exports, imports and anonymizations do not run on `long`, so prints and they do not hold each other up there.
- **Tenant context** is serialized with the job, so jobs run with the same isolation as requests.
- **Sending a job:** there is one way, `erp_core.queue.enqueue_job` (`sdk.enqueue_job` for modules), and its `args` and `kwargs` are what the worker calls the function with. `erp_core.queue.send` refuses a new message that names a `handler` and holds anything else in its `payload`, so a message built by hand fails where it is sent, not in the worker. A job without a tenant or with a text for `args` is refused too, and so is a message that carries `attempts`: the worker's retry sends a failed one again with `send_again` (#598).
- **Suspended tenants:** the dispatcher leaves their outbox rows, `queue.read` their messages, and the scheduler counts their ticks as done without a job, so nothing piles up. `@scheduled(..., while_suspended=True)` is for schedules that only delete what has expired. A message marked `while_suspended` is read all the same.
- **Transactions:** a job runs inside one engine transaction. A job that waits for another server declares `transaction=False`, holds no connection while it waits and opens short transactions with `ctx.transaction()`; it must be idempotent.
- **Delivery is at least once.** A claim is a lease on the message (`WORKER_VISIBILITY_TIMEOUT_SECONDS`): the worker checks and renews it before each start and while the job runs, on a new connection if the old one breaks, and archives the message in one transaction with its next attempt or dead letter. A job still runs twice when a worker dies, blocks its event loop or loses the database for longer than the lease, so jobs are idempotent; an `event_id` makes a job's database changes apply once.
- **Without the database** the worker waits and connects again after growing pauses (1 to 30 s), also when it starts (`erp_worker.database`). Every loop does so by itself, with a time limit on each step, and logs an outage once. A job that loses its connection has not failed: it runs again when its lease ends, up to ten claims; from then on each counts as an attempt, so that a job that breaks its own connection ends in the dead letters. The outcome of a job that is done is written once the database is back.
- **A blocked event loop:** a thread (`erp_worker.stall`) ends the process when the loop has not moved for five minutes, after it has logged which job and where, and counted the attempt. The container restarts it.
- **Health:** `/health` says that the process lives and `/ready` that it has the database, on `WORKER_HEALTH_PORT`.
- **Timeouts:** a timed-out job is cancelled and has failed. One that ignores the cancellation is logged and left behind: its database connections are closed, each further call on them waits a second and fails, so that a handler that keeps trying cannot freeze the worker, and the queue goes on.
- **Error texts** in logs and `events.dead_letters` hold no row values of a database error (`erp_core.error_text`).
- **Shutdown:** on `SIGTERM`/`SIGINT` the worker starts nothing new and lets the job in hand finish within `WORKER_SHUTDOWN_GRACE_SECONDS`; a job cut off rolls back and is retried when its queue lease runs out, without counting as a failed attempt; messages claimed but not started are released as soon as the job in hand has ended. A `CancelledError` nobody asked for is a failed attempt.
- **Scaling path:** if the queue transport's throughput becomes a limit, swap the queue backend (for example, Redis) behind the same `@job` interface.

### 13.4 Outbound webhooks

Tenants subscribe to event types in the admin UI. Deliveries are signed (`X-ERP-Signature: HMAC-SHA256`), retried with exponential backoff, and logged in `webhooks.delivery_log` (optional `webhooks` module, §9.11).

### 13.5 Inbound integrations

Modules expose routers (10.6) for inbound webhooks (payment providers, e-commerce). Inbound requests authenticate with per-integration secrets and are processed as jobs.

### 13.6 MCP server (Model Context Protocol)

`apps/mcp` exposes the ERP to AI agents (coding assistants, copilots) as tools over stdio
(`erp-mcp` console script, FastMCP). Agents get structured tools instead of raw SQL or file reads.

**Document tools** work with a tenant's business documents. They only call the generic API (§12)
over HTTP as the user or service account the server is set up for, never the database: there is no second write path, so
permissions, record rules, workflows, versions and hooks apply exactly as for a person.

| Tool                       | API call                                               | Annotation  |
| -------------------------- | ------------------------------------------------------ | ----------- |
| `doc_describe`             | `GET meta/navigation`, or `GET meta/{entity}`          | read-only   |
| `doc_list`                 | `GET resource/{entity}`, or its `/search`              | read-only   |
| `doc_get`                  | `GET resource/{entity}/{id}`                           | read-only   |
| `doc_create`               | `POST resource/{entity}` with an `Idempotency-Key`     | additive    |
| `doc_update`               | `PATCH resource/{entity}/{id}`                         | destructive |
| `doc_submit`, `doc_cancel` | `POST .../actions/submit`, `.../actions/cancel`        | destructive |
| `doc_workflow_action`      | `POST .../actions/{transition}` (§16, transition name) | destructive |

- **Why this set.** One generic tool per kind of step, for every entity, instead of tools per
  entity. Submit, cancel and workflow actions are separate because clients allow or ask per
  tool: a person can let an agent draft freely and still confirm every submit.
  `doc_workflow_action` refuses `submit`, `cancel` and `amend` for the same reason.
- **Tenancy.** Every document tool takes an explicit `tenant_id` (no ambient tenant, §5). It must
  equal the token's `tenant_id` claim; a mismatch is refused before anything is sent.
- **Sign-in.** Either a service account (§15.2): `ERP_API_CLIENT_ID` with `ERP_API_CLIENT_SECRET_FILE`
  or `ERP_API_CLIENT_SECRET`; or a finished access token of a user or account in `ERP_API_TOKEN_FILE`
  or `ERP_API_TOKEN`. Contradictory settings stop the server at the start. Files are read again for
  every call, so a new secret or token counts without a restart. Secret and token are never a tool
  argument and never in output, errors or logs.
- **Renewal.** With an account, the server renews its token when a call needs one, at a random point
  between 75 and 90 % of its life; calls at once share one request. A `401` of the API renews the token
  and repeats the call once, which is safe because the API refuses a token before it does anything.
  If the account may not sign in, the tools say what can be wrong and what to do, and the server asks
  again after 60 seconds at the earliest (after `X-Retry-After` for a `429`): refused attempts are
  limited per address. While the sign-in service is away, the old token serves until it ends.
- **Connection.** `ERP_API_URL` (no default for these tools), `ERP_AUTH_URL` for a sign-in service with
  an address of its own, and `ERP_API_TIMEOUT_SECONDS` (default 30). Plain `http` is refused for any
  host but the local machine unless `ERP_API_ALLOW_HTTP=true`. Redirects are never followed. Proxy
  variables are ignored for the local machine and followed otherwise; over `https` a proxy only sees
  the encrypted connection.
- **Missing scopes.** The tools are the same for every account, since they are per kind of step and
  scopes are per record type; `doc_describe` names the account's rights, always the present ones. A `403`
  carries `entity` and `right` in its `details`, and the tool names the missing scope.
- **Workflows.** `doc_submit` refuses an entity with a workflow before changing anything and names
  its actions, and so does `doc_cancel` if the workflow has a cancelled state: the same rule as the
  API's (§16).
- **What limits an agent.** Its rights and the client's confirmation per tool. A service account's
  scopes name single actions, so it can create and not submit. A user is coarser: a custom
  role has no rights (tenant rules only tighten module grants, §15.2), so no single user can
  be allowed to create but not submit an entity whose shipped roles grant both. Taking `submit`
  away in the permission matrix works, but for everyone with the role. Per user, the only limits are
  the choice among shipped roles, module profiles and User Permissions. A User Permission hides
  documents together with their table rows (§15.3), but does not restrict entities without a link
  to the restricted one.
- **Retries.** `doc_create` requires an `idempotency_key` chosen by the agent, so a repeated call
  returns the first document. Actions send a key derived from the request, which is safe because
  an action moves the version, and so does an update, which is guarded by its `version` as well. A call that
  never reached the API is sent again after 0.5 and 1.5 seconds; after an unclear answer only reads are.
- **Lists and documents** are bounded (50 documents a page, 40,000 characters), carry the `version` the next
  change needs, and name what was left out;
  engine columns of table rows are dropped. Errors name the fields and the next step.
- **Untrusted text.** Documents hold text written by others. Tool descriptions and the server's
  instructions tell the agent to treat it as data; rights, not instructions, are the safeguard.

**Developer tools** are read-only and describe the checkout and the installation, not a tenant:

| Tool                                    | Input               | Source                                    |
| --------------------------------------- | ------------------- | ----------------------------------------- |
| `ping`                                  | —                   | liveness                                  |
| `list_modules` / `get_module_manifest`  | `module?`           | `modules/*/module.yaml`                   |
| `list_entities` / `get_entity_metadata` | `module`, `entity?` | the module's definitions (7.3)            |
| `get_install_status`                    | `module`            | `meta.module_migrations` (`DATABASE_URL`) |
| `api_health`                            | —                   | `GET {ERP_API_URL}/health`                |

No tool executes DDL or raw SQL. Streamable HTTP (behind auth) is a later phase; stdio keeps the
server local-only by construction.

---

## 14. Remote Modules (Out-of-Process FastAPI Services)

Remote modules are standalone FastAPI apps. Use them for **third-party extensions, untrusted code, different scaling needs, or separate release cycles**.

### 14.1 In-process vs remote

| Capability                        | In-process module    | Remote module                                                        |
| --------------------------------- | -------------------- | -------------------------------------------------------------------- |
| Entities, fields, views, patches  | Yes                  | Yes (via manifest)                                                   |
| Migrations on core database       | Yes                  | **No** (own database; core generates DDL for managed entities, 14.3) |
| Sync hooks inside the transaction | Yes                  | Limited: validation webhooks with timeout                            |
| Controller mixins                 | Yes                  | No                                                                   |
| Async event handlers              | Yes                  | Yes (signed webhooks)                                                |
| Custom API routes                 | Yes, mounted in core | Yes, proxied by core under `/api/v1/m/{module}`                      |
| Calls back into ERP               | Python `ctx`         | REST API with its service account's JWT                              |
| Failure isolation                 | Shares process       | Fully isolated                                                       |
| Trust level                       | First party only     | First or third party                                                 |

### 14.2 Registration

The remote service exposes a manifest endpoint:

```
GET https://loyalty.example.com/.well-known/erp-module
```

```json
{
  "name": "loyalty_cloud",
  "version": "2.1.0",
  "depends": ["crm>=1.2", "sales>=1.0"],
  "metadata_url": "/erp/metadata",
  "subscriptions": ["sales.SalesInvoice.submitted", "sales.SalesInvoice.cancelled"],
  "validation_hooks": [
    {
      "entity": "sales.SalesOrder",
      "event": "validate",
      "path": "/erp/hooks/validate-order",
      "timeout_ms": 800,
      "on_failure": "allow"
    }
  ],
  "routes_prefix": "/erp/api",
  "scopes": [
    { "entity": "crm.Customer", "actions": ["read"] },
    { "entity": "loyalty.Member", "actions": ["create", "write"] }
  ]
}
```

An admin registers it (`erp modules register-remote <url>`); the core stores it, syncs metadata, creates a **service account** (an identity user, 15.1) for it with the requested scopes (admin approves), and starts routing.

### 14.3 Communication

- **Core → remote:** HTTPS with HMAC-signed payloads and a timestamp (replay protection).
- **Remote → core:** generic REST API with a short-lived JWT from the module's service account (scoped, tenant-bound; the secret is rotated by the platform admin).
- **Validation hooks:** called synchronously during `validate` with a strict timeout. `on_failure: allow | deny` decides what happens if the remote is down. Default is `allow` for non-critical checks.
- **Data storage:** remote modules store their own data in their own database, or in **managed entities** they define via metadata. Managed entities live in the core database and are written only through the core API.
- **Managed entity tables:** remote modules never send SQL. When a remote module is registered or upgraded, the core generates the DDL itself from the entity metadata, with the compiler that generates a module's tables (6.3): the standard columns plus one typed column per field, using the field type map in 7.2. Tables go in a dedicated schema per remote module (`rm_<module>`). Only additive changes are applied automatically (new tables, new nullable columns). Type changes, removals, and new required fields wait for platform admin approval and follow the expand/contract rule (9.6). The DDL plan is shown to the admin at registration together with the requested scopes.

### 14.4 Remote module SDK (Python)

A small SDK package keeps remote modules simple:

```python
from fastapi import FastAPI
from erp_remote_sdk import ErpModule, ValidationResult

app = FastAPI()
erp = ErpModule(app, manifest="module.json")


@erp.on_event("sales.SalesInvoice.submitted")
async def award_points(event, client):
    inv = await client.get("sales.SalesInvoice", event.document_id)
    await client.create(
        "loyalty.PointEntry",
        {"customer": inv["customer"], "points": int(inv["grand_total"] // 100)},
    )


@erp.validation_hook("sales.SalesOrder", "validate")
async def check_order(doc) -> ValidationResult:
    return ValidationResult.ok()
```

The SDK handles signature verification, token refresh, retries, and idempotency.

---

## 15. Authentication and Permissions

### 15.1 Authentication

- **The auth sidecar** (`apps/auth`, BetterAuth on Node 22, default port 8001) owns identity: email and password sign-in, sessions (an httpOnly first-party cookie), email verification, password reset and sign-in rate limiting (database-backed, shared by replicas, `AUTH_SIGN_IN_RATE_LIMIT` per client address per minute). The web origin forwards `/auth/` to it (Vite dev proxy, nginx `location /auth/`), so the cookie stays first-party. Two-factor and passkeys are later BetterAuth plugins (#133).
- **Identity data** lives in its own database on the same Postgres instance (ADR 0012): `<main database>_identity` by default, or `IDENTITY_DATABASE_URL`. Its schema `identity` (`user`, `session`, `account`, `verification`, `jwks`, `rate_limit`) comes from `db/identity/migrations`, which `erp db migrate` applies after the main migrations (creating the database when missing); the sidecar never migrates at runtime, and a schema-drift test compares BetterAuth's expected schema with the migration. Only the sidecar connects to it at run time, as login role `erp_auth` (`AUTH_DATABASE_URL`): `CONNECT` on the identity database and DML on its identity tables only, the one role and grant the project keeps. No backend component reads it (6.8): the engine asks the sidecar's internal API (`erp_core.identity`, below).
- **`core."user"` and the identity user.** `core."user".id` (and `core.service_account.auth_user_id`) is the sidecar's user id. There is no foreign key across databases: a kernel write hook (`erp_core.kernel.access_guards.require_identity_user`) refuses a `core."user"` insert when the sidecar does not know the id. `require_account_identity` checks `core.service_account.auth_user_id` the same way, and an identity is a person or an account, never both. Nothing cascades across the databases either: deleting a user in the sidecar leaves its kernel rows, which are removed explicitly.
- **Tenancy stays in the kernel.** The BetterAuth organization plugin is not used: tenants, roles, memberships and invitations are `core.*` data.
- **Tokens:** the sidecar's JWT plugin issues short-lived ES256 access tokens (1 h), served by `GET /auth/token` and published at `/auth/jwks`. The payload comes from the engine: the sidecar calls `GET /internal/v1/token-claims/{user_id}` on the API's internal listener (`ENGINE_INTERNAL_HOST`/`ENGINE_INTERNAL_PORT`, a port of its own the public app does not serve and deployments never publish; `ENGINE_INTERNAL_URL`, bearer `AUTH_INTERNAL_SECRET`), answered by `erp_core.kernel.claims.token_claims`: `tenant_id`, `principal_type: "user"`, `roles` and `platform_admin` (service accounts get theirs another way, below); the sidecar adds the user's `email`. The sidecar accepts only that exact shape (a UUID `tenant_id` or none, the `principal_type`, a string array, a boolean `platform_admin`, no other keys); a failed call or any other answer fails the token, never an empty claim set.
- **FastAPI** verifies the JWT on every request against the sidecar's JWKS (`JWT_JWKS_URL`, `JWT_ISS`, `JWT_AUD`; asymmetric RS256/ES256 only, no shared secret).
- **Multi-tenant users:** a user can belong to several tenants. The claims call only receives the user, so the active tenant is **stored**: `core.user.active_tenant_id`.
  - On first login it defaults to the user's only (or most recently used) tenant.
  - `POST /api/v1/session/switch-tenant` checks membership in `core.user_role` and updates `active_tenant_id`; the client then fetches a fresh token from `GET /auth/token`. The claims builder reads the stored value, re-checks membership, and writes `tenant_id` and `roles` into the new token. Somebody who is deactivated in the stored tenant gets another one where they are active, one that is not suspended first; without any, the token names no tenant. The client also refreshes the token before it expires.
  - A token whose `tenant_id` the user no longer belongs to is rejected by the API, even before it expires.
- **Engine to sidecar:** user administration (invitations, create, read, update, delete, password recovery, revoking sessions) and every read of sign-in data go through the sidecar's internal admin API under `/internal/v1` (`AUTH_INTERNAL_URL`), authenticated with the bearer `AUTH_INTERNAL_SECRET`, refused while the secret is unset and never routed to browsers. The reads are `GET /users/{id}`, `POST /users/lookup` (by ids, or by email case-insensitively), `GET /users/{id}/sessions` (active sessions, newest first, never the token) and `POST /users/{id}/revoke-sessions`; the API, the worker and the `erp` CLI all use them. The other direction, the API's `/internal/v1/token-claims/{user_id}`, uses the same secret. Mail (invitations, verification, recovery) uses the same `JUSTERP_SMTP_*` relay as notifications. Invitations refuse to run while the sidecar allows public sign-up without email verification.
- **One identity system: the auth sidecar.** Only the BetterAuth sidecar issues and signs JWTs and stores passwords; the engine itself never does. The one exception is the personal API key below, which the engine stores only as a hash. Every other caller, human or machine, is an identity user, and every request carries a sidecar-issued JWT verified the same way.
  - **People** sign in with email and password; further methods (two-factor, passkeys, SSO) are added as BetterAuth plugins, with their tables in a platform migration.
  - **Service accounts** cover workers, integrations, remote modules (14.2), print agents and desktop/mobile devices, MCP clients, CI jobs and scripts using the public API. Each one is a row in `core.service_account` (tenant, name, scopes, limits, who answers for it) with an identity user that has no password, created by the core through the internal admin API. What it may do is decided by scopes (15.2, ADR 0014).
  - A service account signs in at `POST /auth/service-account/token` with its id and a secret, and gets a token of 15 minutes. The sidecar sends only the hash of the secret to the engine (`POST /internal/v1/service-account-claims`). The token names the secret (`secret_id`) and carries no scopes: the API reads the account, the secret and the scopes on every request, so disabling, revoking and changing scopes work at once. An account has at most two live secrets, stored as hashes, so one can replace the other without a stop.
  - **Public API authentication (decided for now, issue #104): personal API keys.** A user creates keys for themselves. A key belongs to one user, is scoped to that user's tenant and to no more than that user's permissions, can be revoked at any time, and is stored only as a hash (proposed: the secret is shown once, at creation). Like a JWT, a key is checked on every request: the user must still be a member of the tenant and the key must not be revoked. OAuth client credentials may be added later. Service accounts (above) are unchanged, and third-party apps acting for a user use a service account until an OAuth provider plugin is adopted in the sidecar. Proposed: personal API keys replace the earlier idea of personal access tokens as service accounts owned by a user. How a key is presented to the API, and whether it is exchanged for a JWT, is still open.
  - JWTs are short-lived. On every request the API also checks that the user is still a member of the tenant, or that the service account is still enabled, so revoking access takes effect before the token expires. The same query asks whether the tenant is suspended. Signing a member out revokes their sessions through the sidecar's `POST /internal/v1/users/{id}/revoke-sessions`; after deactivating or removing one the worker does so (`core.end_sessions`), unless they still work in another tenant, so neither needs the sidecar to answer.
  - A **suspended tenant** (`core.tenant.status`, `erp tenant suspend|resume` with a reason for the audit log) refuses every request of people and service accounts with 403 `tenant_suspended`. Only listing one's tenants and switching to another still work (`CurrentPerson` in `erp_core.deps`: a verified token, no membership).
  - Request signing is not identity: outbound webhooks and core → remote calls stay HMAC-signed (13.4, 14.3), and inbound webhooks verify their integration's secret, then run as that integration's service account.
- **Platform admins** operate the deployment, not a tenant: they install, upgrade, and uninstall modules at database level (9.7), register remote modules (14.2), set platform limits (6.5), and create tenants. They are listed in `core.platform_admin` (user id, granted by, granted at), a table no tenant role can write. The flag reaches the JWT as a `platform_admin: true` claim and is checked on every platform endpoint (`/api/v1/platform/...`). It gives **no** access to tenant data: reading a tenant's documents still needs a role in that tenant, and support access goes through an audited, time-limited `ctx.sudo()` grant.

### 15.2 Permission model (four layers)

| Layer                 | Question it answers                                                            | Defined in                                 |
| --------------------- | ------------------------------------------------------------------------------ | ------------------------------------------ |
| **Role permissions**  | Can this role read/create/write/delete/submit/cancel/export/print this entity? | `meta.permission`                          |
| **Field permissions** | Can this role see or edit fields at permlevel N?                               | `meta.field.permlevel` + `meta.permission` |
| **Record rules**      | Which rows can this user see or change?                                        | `meta.record_rule`                         |
| **Tenant isolation**  | Is this row in the user's tenant?                                              | Engine filter (`tx.connection`, stores)    |

**Service accounts** (ADR 0014) have no roles. The same decision (`erp_core.permissions.PermissionStore`) answers for them from their **scopes**, a record type with actions (`read`, `create`, `write`, `delete`, `submit`, `cancel`, `amend`, `report`, `export`) and field levels, and from **limits** to certain records, which work like User Permissions. On every request the answer is also bounded by what the people who answer for the account may do at that moment: whoever set the scopes, and whoever issued the secret. Routes are closed to accounts unless their endpoint is marked with `@allow_service_accounts` (`erp_core.deps`), and a test lists the open ones. Singletons and record types with `people_only: true` can't be opened by any scope. Workflow steps and shares never count for an account.

### 15.3 Record rules

Expressed in the same filter DSL, with user variables:

```yaml
# Sales users see only their own territory's orders
entity: sales.SalesOrder
roles: [Sales User]
apply_to: [read, write]
filter:
  or:
    - { field: owner_id, op: "=", value: "$user.id" }
    - { field: territory, op: in, value: "$user.territories" }
```

Record rules are **added to every query** by the query builder (lists, reports, link searches, exports), so there is no way to bypass them through a different endpoint.

**Rows of child tables follow their document** (issue #415). A child type can be listed, searched, aggregated and exported under its own key, but it has no customer, owner or share of its own, so the engine asks the parent: a row is visible exactly when its document is (record rules, owner grants, User Permissions, shares, not deleted) and the user may see the `table` field it sits in; what is attached to a row changes only when the document may. A child type used by several parents follows the one its row belongs to, and a child of a child is judged up to the root. Grants on the child type still decide which of its fields show, and record rules or User Permissions set on the child type itself can only hide more, and only where rows are read under their own type: opening the document shows all of them. The rule lives in `erp_api/resource/row_access.py`, behind the same record clause every query appends; `tools/ci/check_row_access.py` fails on a query that skips it, and posting or conversion code that must read rows without it is listed with a reason in `tools/ci/row_access_allowlist.toml`.

### 15.4 Where permissions are enforced

- **Engine:** all four layers, for every read and write.
- **Bulk files:** `read` shows records page by page; a file with many of them (list export, report file, statement CSV) needs `export` on every record type it shows, and printing needs `print`. The right is checked again when a worker makes the file and when it is fetched, and a job belongs to the person who asked for it (issue #492). The file is stored with what it shows, expires after seven days and goes with an anonymization (issue #512).
- **Database:** integrity only: composite `(tenant_id, x)` keys keep references inside one tenant, and constraints guard what they can; ledgers and documents are guarded by kernel write hooks (6.7). It filters no rows. Engine enforcement is sufficient because the engine is the **only** path to business tables, for reads as well as writes: no client connects to the database, only engine code may reach business tables (6.8) and Realtime does not read those tables (6.4, 17.3); every engine statement carries the tenant predicate, proven by the runtime and CI guards (6.4).
- **Frontend:** only hides what the user cannot use. Never trusted.

---

## 16. Workflow Engine

Configurable approval flows on any entity.

```yaml
# modules/purchasing/metadata/workflows/purchase_order_approval.yaml
workflow: PurchaseOrderApproval
entity: purchasing.PurchaseOrder
state_field: workflow_state
states:
  - { name: Draft, docstatus: 0, edit_roles: [Purchase User] }
  - { name: Pending Approval, docstatus: 0, edit_roles: [] }
  - { name: Approved, docstatus: 1 }
  - { name: Rejected, docstatus: 0, edit_roles: [Purchase User] }
  - { name: Cancelled, docstatus: 2 }
transitions:
  - { from: Draft, action: Submit for Approval, to: Pending Approval, roles: [Purchase User] }
  - {
      from: Pending Approval,
      action: Approve,
      to: Approved,
      roles: [Purchase Manager],
      condition: "doc.grand_total <= 100000",
    }
  - {
      from: Pending Approval,
      action: Approve (Director),
      to: Approved,
      roles: [Director],
      condition: "doc.grand_total > 100000",
    }
  - {
      from: Pending Approval,
      action: Reject,
      to: Rejected,
      roles: [Purchase Manager, Director],
      require_comment: true,
    }
  - { from: Approved, action: Cancel, to: Cancelled, roles: [Purchase Manager] }
```

- **Conditions** use a small safe expression language (parsed, not `eval`), with access to `doc`, `user`, and `today`.
- **Transitions** run through `POST .../actions/{action}`, which fires `workflow.{state}` events and the normal submit/cancel hooks when `docstatus` changes.
- **Nothing else moves a document.** While an entity has an active workflow, `docstatus` and `workflow_state` change only through its transitions, with their roles and conditions. The plain submit is refused with the actions the caller can take now; so is the plain cancel if the workflow has a cancelled state. Otherwise the plain cancel stays with the `cancel` right and leaves no `workflow_state`. An amended document starts in the initial state. The guarantee is the kernel's document rule (6.7), so module code, raw writes and imports are held to it too. Only system code that posts a document derived from an approved one may pass, with `skip_workflow="<reason>"` of the SDK's `submit_document` and `cancel_document`: a literal reason, recorded in the audit trail.
- **A changed workflow** does not rewrite documents. A draft whose state the workflow does not have is in the initial state. A submitted document in that position can only be cancelled: through the workflow's cancelling transitions if it has a cancelled state, otherwise with the plain cancel. `erp metadata workflow-states` lists such documents.
- **The UI** renders available transitions as buttons, based on current state, user roles, and conditions.
- **Notifications and SLAs:** optional per state (notify roles on entry, escalate after N hours via a scheduled job).
- **Tenants** can create or edit workflows in the admin UI (stored as customizations).

---

## 17. Frontend Architecture

### 17.1 App structure

```
apps/web/src/
  app/                 # shell: auth, layout, navigation, tenant switcher
  engine/
    metadata/          # fetch + cache compiled metadata (TanStack Query, ETag)
    renderer/
      FormView.tsx     # renders form layout tree
      ListView.tsx     # TanStack Table + filters + saved views
      KanbanView.tsx
      CalendarView.tsx
      ReportView.tsx
    fields/            # default widget per field type
    schema/            # metadata -> Zod schema at runtime
    actions/           # submit, cancel, workflow transitions, module actions
    registry/          # widget, slot, route, action registries
    store/             # zustand: session (tenant/user), ui (toasts, palette)
  modules/             # generated import list of installed frontend modules
```

### 17.2 Metadata-driven rendering

```tsx
// Simplified FormView
export function FormView({ entity, id }: { entity: string; id?: string }) {
  const meta = useEntityMeta(entity); // compiled metadata
  const doc = useDocument(entity, id);
  const schema = useMemo(() => buildZodSchema(meta), [meta]);
  const form = useForm({ resolver: zodResolver(schema), values: doc.data });

  return (
    <FormProvider {...form}>
      <Slot name={`${entity}.form.actions`} doc={doc.data} />
      <LayoutNode node={meta.views.form.layout} meta={meta} />
      <Slot name={`${entity}.form.footer`} doc={doc.data} />
    </FormProvider>
  );
}

function FieldNode({ field, meta }: FieldNodeProps) {
  const def = meta.fields[field];
  const Widget = widgetRegistry.resolve(meta.key, def); // entity-specific override, then type default
  return <Widget def={def} />;
}
```

**Default widget map (shadcn/ui):**

| Field type   | Component                             |
| ------------ | ------------------------------------- |
| `data`       | `Input`                               |
| `text`       | `Textarea`                            |
| `select`     | `Select`                              |
| `check`      | `Checkbox` or `Switch`                |
| `date`       | `Popover` + `Calendar`                |
| `link`       | `Command`-based async combobox        |
| `table`      | Editable `DataTable` (TanStack Table) |
| `currency`   | `Input` with locale formatting        |
| `attachment` | Upload dropzone + preview             |

**Expressions** like `depends_on: "doc.status == 'To Bill'"` are evaluated client-side with the same safe expression grammar the backend uses.

### 17.3 Live updates

- Live updates use the API's **server-sent events stream** (`GET /api/v1/realtime/stream`), fed by `LISTEN/NOTIFY` from the outbox dispatcher. Database-level change feeds would need `select` on business tables for a client role and would send whole rows, skipping field permissions and record rules.
- The worker's outbox dispatcher publishes a minimal message per change over `LISTEN/NOTIFY` (`realtime_hints`): `{ tenant_id, entity, id, version, event }`, with no field values.
- Subscriptions are **private** and tenant-scoped: the stream verifies the caller's bearer token (`Authorization` header, never a token in the URL), checks `read` on every requested entity (403 otherwise, like the resource API), and only sends hints whose `tenant_id` equals the caller's tenant, so a hint can never leak across tenants. Each API replica holds one `LISTEN realtime_hints` connection and fans hints out in memory; heartbeat comments keep proxies from closing idle streams.
- Clients subscribe to the entities they have on screen and treat messages as **invalidation hints**: they refetch through the API, so all four permission layers apply. A hint for a record the user cannot see costs one refetch that returns nothing new. Hints are filtered per entity, not per record rule: like the old Broadcast design, a user limited by record rules can observe the ids and timing of records they cannot open — never their contents.
- One stream per tab carries every subscribed entity (HTTP/1.1 allows six connections per origin, so one stream per entity would starve tabs with several views open); the stream re-opens when the entity set changes. Same-origin deployments should terminate HTTP/2 at the ingress so the stream multiplexes with page traffic instead of holding an HTTP/1.1 connection.

### 17.4 Frontend module API

```ts
// modules/loyalty/frontend/src/index.ts
import { defineFrontendModule } from "@justerp/engine";
import { AdjustPointsButton } from "./widgets/AdjustPointsButton";
import { LoyaltyBadge } from "./widgets/LoyaltyBadge";
import { PointsHistory } from "./widgets/PointsHistory";
import { LoyaltyDashboard } from "./pages/LoyaltyDashboard";

export default defineFrontendModule({
  name: "loyalty",

  // Replace the widget for one field
  widgets: {
    "crm.Customer.loyalty_tier": LoyaltyBadge,
  },

  // Inject components into named slots
  slots: {
    "crm.Customer.form.footer": PointsHistory,
    // Buttons on documents
    "crm.Customer.form.actions": AdjustPointsButton,
  },

  // New pages
  routes: [
    { path: "/loyalty", component: LoyaltyDashboard, permission: "loyalty.PointEntry:read" },
  ],

  // Navigation entries
  navigation: [{ section: "Sales", label: "Loyalty", path: "/loyalty", icon: "Gift" }],
});
```

**Icons:** `icon` values are [Lucide](https://lucide.dev) icon names (PascalCase, as exported by `lucide-react`). `@justerp/ui` resolves a name to a component and falls back to a neutral icon for an unknown name, so a typo never breaks a page. `lucide-react` is the only icon set in the codebase (ISC license, allowed by `license-policy.toml`).

**Standard slot names:** `{entity}.form.footer`, `.form.actions`, `.list.toolbar`, `.list.row_actions`, `app.dashboard.widgets`, `app.header.actions`, `app.mobile.tabs`. The app renders every one of them, and the registry refuses any other name or an unknown key of the definition, so nothing a module registers stays invisible. `{entity}` may stand for one record type or, written literally, for all of them.

### 17.5 Loading frontend modules

| Phase       | Approach                                                                                                                                     | Trade-off                                                                                                |
| ----------- | -------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| **Phase 1** | **Build-time:** monorepo packages; a generated `modules/index.ts` imports every installed module; app rebuilds on install                    | Simple, type-safe, fast. Requires a rebuild per module change                                            |
| **Phase 2** | **Runtime:** module bundles as ES modules loaded via dynamic `import()` from a manifest; shared deps (React, engine, shadcn) via import maps | Install without rebuild. More complex; third-party code runs in your app, so restrict to trusted modules |

Modules **disabled for a tenant** are filtered out at runtime using `GET /api/v1/meta/navigation`, even when bundled.

### 17.6 Admin customization UI

- **Customize Form:** drag-and-drop layout editor that writes `view_patch` customizations.
- **Field manager:** add custom fields, override properties.
- **Workflow designer:** state/transition editor.
- **Permission manager:** role × entity matrix, record rules.
- **Report builder:** see Section 18.
- **Print format editor:** HTML/Jinja template with live preview.
- **Theme editor:** override design tokens with live preview and a contrast check (17.7).

### 17.7 Theming and design tokens

Every color, radius, border width, shadow, spacing step and font stack is a **design token** defined in one config file, `packages/ui/themes/justerp.theme.json` (schema: `schemas/theme.schema.json`). The `@justerp/ui` theme engine compiles it to CSS custom properties with shadcn/ui names (`--background`, `--primary`, `--radius-md`, ...). Components only use tokens; no literal colors.

```
justerp.theme.json  ->  resolveTheme()  ->  checkContrast()  ->  themeToCss()  ->  theme.css (:root, both modes)
tenant theme JSON   ->  resolveTheme(base, override)  ->  same checks  ->  CSS scoped to :root[data-brand="<id>"]
```

- **Modes:** light and dark for every theme. Mode follows `prefers-color-scheme` unless `<html data-theme="light|dark">` is set (user preference).
- **User themes** are small override files (`"extends": "justerp"`) that list only the tokens they change. A recolored fill without its `*-foreground` gets white or ink, whichever reads better. Aliases (`"ring": "{primary}"`) follow the override.
- **Validation:** only known tokens; colors are hex only, lengths plain units, shadows plain lengths and hex colors, font stacks names only. No `var()`, `url()` or other functions, so a tenant theme can never inject CSS. Every theme must pass the base config's **contrast rules** (WCAG 2: 4.5:1 for text, 3:1 for control borders, focus ring and chart marks) in both modes, or it is rejected with the failing pairs.
- **Tenant themes** are `theme` customizations (Section 8), edited in the theme editor (17.6) and served by `GET /api/v1/meta/theme` with an ETag. The frontend compiles them with the same engine at runtime and sets `data-brand` on `<html>`. A company in a multi-company tenant may have its own theme (letterhead colors in print formats use the same tokens).
- **The design system reference** is generated from the same config (`build:theme --tokens`), so docs and code cannot drift.

### 17.8 Phones and the installable app

- **One breakpoint, 768 px** (Tailwind `md`). Styles use `max-md:`; components whose markup differs use `useIsCompact()` from `@justerp/ui`, which reads the media query during the first render so the wrong layout never flashes. The behaviour lives in the shared components, so modules get it from their metadata (`apps/docs/public/frontend/phones.md`).
- **Lists** are cards, **child tables** are cards with an edit sheet, and the main **form** actions sit in a sticky bar above the tab bar. Totals are never computed in the browser: after a row changes, the form says they follow on save.
- **Service worker** (`apps/web/src/pwa`, bundled by a small Vite plugin). It may store only what the build lists: its content-hashed files under `/assets/`, plus one static offline page. Pages always come from the network, so a deployment is live on the next load. `/shared/` files keep their names across builds and are therefore never stored.
- **Updates:** the build id is a hash of the shipped files and of the bundled worker, and stands in both `index.html` and `sw.js`. A waiting worker with the page's own id takes over silently; a different id shows the "new version" notice, because reloading by itself would lose unsaved input.
- **Edits are safe:** widgets write as the user types, saved child rows are known by their id, and an open row holds back live updates. `NavigationGuard` asks before unsaved input is left behind; on phones Back closes an open sheet, dialog or menu first. Every action on a document (submit, cancel, workflow) saves the edits before it runs, and does not run when that fails. That needs a data router, so the shell mounts its routes under one.
- **Renewing a session** (`apps/web/src/app/session.ts`) swaps the token and keeps tenant, roles and open forms; a failed renewal is repeated, at the latest when the browser is online or visible again. A request the API refuses is sent once more with a renewed token, but only when that token is for the same user and tenant; otherwise it fails and says why, so nothing is written under another name or in another tenant. When the session is over or moved to another tenant by itself, unsaved input and refused saves keep their page and a notice says how to go on.
- **The end of a session** (signed out here or in another tab, expired, replaced by another user) clears the query cache, the stored app files and every stored value of the user. Tabs tell each other over a `BroadcastChannel`. Only the device's language and light or dark mode stay.
- Not built yet: web push, offline data, a `mobile` view type, camera scanning and native apps (#108).

---

## 18. Reporting

| Report type                  | Built by               | How it runs                                                                                                                                                        |
| ---------------------------- | ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| **Report builder** (no code) | Admins and power users | Entity + fields + filters + group by + aggregates, compiled through the query builder (permissions apply)                                                          |
| **Query reports**            | Module developers      | Parameterized SQL in YAML; refused at registration unless every table is proven anchored to `:tenant_id` (6.4); record rules applied via a required filter wrapper |
| **Script reports**           | Module developers      | Python function returning columns and rows (for complex logic like aging, financial statements)                                                                    |
| **Dashboards**               | Admins                 | Charts and number cards built on saved reports                                                                                                                     |

**Currencies:** amounts in two currencies are never added up, compared or drawn on one axis, and a report converts nothing. An amount names the field with its currency in the metadata (`options.currency_field`; `parent.<field>` for a row; `company_currency` when it is always in the company's). A grouped report, its file and the aggregate endpoint then have one line per group and currency, while limits and "Other" count groups. An amount that names neither is added up with a note that its currency is not known.

**Performance:**

- Run heavy reports on a **read replica** when available.
- **Postgres and read replicas are the report engine**, with no OLAP store for now (decided, ADR 0011, `apps/docs/internal/adr/0011-report-engine.md`). The ADR names the initial load thresholds that would trigger one: interactive report p95 above 10 s for two weeks, replica lag above 30 s or replica CPU above 70 percent for a week after materialized views are in place, or one tenant's largest reporting entity above 100 million rows. They are revised once real load data exists.
- Use **materialized views** refreshed by a scheduled worker job for expensive aggregates (for example, monthly sales by item).
- Long reports run as **jobs**, with results stored and the user notified.
- **Exports** (CSV, XLSX, PDF) always run as jobs.

---

## 19. Audit, Versioning, and Compliance

- **Audit hook** (a kernel after-write hook of the engine's write layer, issue #357) on every entity table and the permission and membership tables writes to `audit.change_log` in the writer's transaction: tenant, entity, document, action, actor, request id, timestamp, and a JSON diff of changed fields. The log is append-only (a kernel before-write hook); partition maintenance is a worker job.
- **Document timeline:** UI shows versions, comments, workflow transitions, emails, and attachments in one activity feed.
- **Immutability:** submitted documents and ledger entries are protected by kernel write hooks on every write through the data layer (updates rejected except allowed fields).
- **Retention:** audit partitions by month (native partitioning, created and dropped by the worker's daily maintenance job) with configurable retention.
- **Data export:** tenants can export all their data (supports GDPR access requests and offboarding).
- **Personal data:** fields can be flagged `personal_data: true`, enabling anonymization jobs.

---

## 20. Core Business Services

Shared building blocks every module uses, provided by `core`:

| Service                          | Purpose                                                                                            |
| -------------------------------- | -------------------------------------------------------------------------------------------------- |
| **Naming series**                | `SO-.YYYY.-.#####` patterns with per-tenant counters, gap-free when required (row-locked counters) |
| **Ledger framework**             | Base pattern for append-only ledgers (stock ledger, general ledger) with reversal on cancel        |
| **Currency and exchange rates**  | Multi-currency amounts, rate tables, rounding rules; daily central bank rates (`exchange_rates`)   |
| **Units of measure**             | UOM and conversion factors                                                                         |
| **Tax engine interface**         | Pluggable tax calculation (country modules provide implementations)                                |
| **Attachments**                  | Files in RustFS (S3), linked via `core.attachment` with permission checks                          |
| **Comments, mentions, activity** | Collaboration on any document                                                                      |
| **Notifications**                | In-app, email, and webhook channels with templates                                                 |
| **Print formats**                | Jinja HTML templates rendered to PDF in the worker                                                 |
| **Import / export**              | CSV/XLSX with mapping, validation preview, and error reports                                       |
| **Localization**                 | Translations (UI and metadata labels), date/number formats, country packs                          |
| **Settings**                     | Per-tenant and per-module settings entities (singleton documents)                                  |

### The ledger rule

**Never store a balance you cannot rebuild.** Stock levels (`inventory.Bin`) and account balances are caches derived from ledger entries and can be recomputed by a job at any time.

```
StockEntry (submitted) -> StockLedgerEntry rows (append-only) -> Bin (cached balance)
SalesInvoice (submitted) -> GLEntry rows (debits = credits, enforced by constraint trigger) -> Account balances
```

---

## 21. Repository Layout and Developer Workflow

```
JustERP/
  apps/
    api/                  # FastAPI app factory: loads core + installed modules
    worker/               # worker entrypoint (same codebase as api)
    auth/                 # BetterAuth sidecar (Node, TypeScript): identity, sessions, JWT/JWKS
    web/                  # React app
    mcp/                  # MCP server for AI agents (stdio, FastMCP)
    docs/                 # Docusaurus site: internal/ (contributors) and public/ (users, admins, module developers)
  packages/
    erp-core/             # Python: engine, metadata compiler, hooks, permissions, query builder
    erp-remote-sdk/       # Python SDK for remote modules
    engine-web/           # @justerp/engine: renderer, registries, defineFrontendModule
    ui/                   # shared shadcn/ui components and theme
  modules/
    masterdata/           # optional: Currency, UOM, Country
    exchange_rates/       # optional: daily rates from central banks
    labels/               # optional: label printing, PDF and ZPL
    crm/
    sales/
    purchasing/
    inventory/
    accounting/
    hr/
  db/
    Dockerfile            # dev/test image: postgres:17 plus pgTAP (production needs none)
    migrations/           # platform-level migrations (schemas, roles, core helpers), `erp db migrate`
    tests/                # pgTAP, `erp db test`
  tools/
    erp-cli/              # erp modules / tenant / metadata / dist / build / dev / test commands
  deploy/
    helm/justerp/         # Helm chart (see Deployment below)
  justerp.deploy.yaml     # distribution manifest (9.8)
  docker-compose.yml      # db (Postgres 17), migrate, auth, api, worker, web, rustfs (S3)
```

**Tooling:** `uv` (Python workspaces), `pnpm` workspaces (frontend), `ruff` + `mypy`, `eslint` + `tsc`, Docker Compose for the local Postgres and RustFS.

### Daily workflow

```bash
docker compose up -d --wait db rustfs    # plain Postgres 17 (pgTAP included) and RustFS
uv run erp db migrate                    # apply platform migrations (erp db status, erp db reset)
pnpm --filter @justerp/auth dev          # auth sidecar on :8001
uv run erp modules install --all         # migrate + sync metadata
uv run erp tenant create demo --admin-email admin@example.com --with-sample-data
uv run erp dev                         # api + worker + web app with reload
```

This is the platform contributors' flow. **Module developers** use `erp dev` and `erp test` from their own module repository instead (9.10), without cloning this repository.

### Documentation

All documentation is written in **Docusaurus**: one site in `apps/docs` with an `internal` docs instance (contributor guide, ADRs, runbooks) and a `public` one (user and admin guides, module authoring, API reference, self-hosting). `README.md`, this file (cited by section number in code and issues) and `skills/*.md` stay at the repository root and are rendered by the site, not copied. A change that alters behaviour, commands, APIs or procedures updates the docs in the same pull request, and the docs build (broken links and anchors fail it) is a CI gate. The full directive is in `skills/DOCS.md`.

### Adding a field to a module (developer)

1. Add the field to the entity's class in `definitions/`.
2. Run `erp db revision inventory -m <what>`, review the generated migration and commit it with the definition.
3. Optionally place it in the view YAML.
4. Run `erp modules upgrade inventory`. Form, list, API, filters, and reports update automatically.

### Deployment (Kubernetes / Helm)

The `deploy/helm/justerp` chart runs a distribution built by `erp build` (9.8):

| Resource                | Purpose                                                                                     |
| ----------------------- | ------------------------------------------------------------------------------------------- |
| `api` Deployment + HPA  | Stateless FastAPI pods; readiness and liveness on `/health`                                 |
| `worker` Deployments    | One Deployment per queue pool (`default`, `long`, `events`, `webhooks`), scaled separately  |
| `auth` Deployment       | BetterAuth sidecar: public listener (`/auth`) and cluster-internal admin listener           |
| `web` Deployment        | Static frontend                                                                             |
| `migrate` Job           | Helm `pre-install` / `pre-upgrade` hook: `erp db migrate`, then `erp modules upgrade --all` |
| Ingress                 | Routes `/api` to `api`, `/auth` to `auth` and the rest to `web`; TLS via cert-manager       |
| ConfigMap / Secret refs | Non-secret config in values; secrets from existing Secrets or External Secrets              |
| PodDisruptionBudgets    | Keep `api`, `auth` and `worker` available during node drains                                |

- **PostgreSQL** is external: any Postgres 17 (self-managed, RDS, Cloud SQL, Neon, ...) with `pgcrypto`; the chart takes two connection URLs from existing Secrets: the application role (api, workers, migrate; it owns the main and the identity database) and the sidecar's `erp_auth` on the identity database.
- **Auth sidecar** runs as its own Deployment; the ingress routes `/auth` to its public listener, and its internal listener stays inside the cluster.
- **The api's internal listener** (token claims for the sidecar, port 8003) has a ClusterIP Service of its own that the ingress never routes. It runs inside each api process, so api pods run one worker process each and scale by replicas.
- **Object storage** is RustFS as an optional subchart, or any external S3 endpoint.
- **Dedicated tenant tier** (Section 5) is one Helm release per dedicated customer, pointing at that customer's own database.

---

## 22. Testing Strategy

| Level               | Tooling                      | What it covers                                                                                                         |
| ------------------- | ---------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| **SQL**             | pgTAP                        | Constraints, composite tenant keys, grants, no-RLS assertion (immutability: kernel hooks)                              |
| **Engine unit**     | pytest                       | Metadata compiler, patch engine, filter DSL, expression language                                                       |
| **Module**          | pytest + test tenant fixture | Controllers, hooks, workflows against a real database (transaction rollback per test)                                  |
| **Contract**        | pytest + SDK test harness    | Remote module manifests, signatures, event payload schemas                                                             |
| **Frontend**        | Vitest + Testing Library     | Renderer, widgets, Zod generation                                                                                      |
| **End to end**      | Playwright                   | Critical flows: order to cash, procure to pay, stock movements                                                         |
| **Isolation suite** | pytest                       | Every endpoint called with tenant A's token against tenant B's IDs must fail; this, not the database, proves isolation |
| **Upgrade tests**   | CI                           | Install previous release, add customizations, upgrade, verify customizations still apply                               |

Standalone module repositories run the same levels with `erp test` (9.10), including a compatibility run against the lowest and highest platform versions in their declared range.

---

## 23. Security Considerations

- **Single data path:** only engine code reaches business tables (no reads either), declared in `erp_core.data.components` and enforced at run time and in CI (6.8); no client connects to the database; live updates are hint-only SSE (no row data, refetch through the API).
- **Tenant scoping proven, not assumed:** every statement on a tenant table carries `tenant_id = <request tenant>`; the runtime guard (`ERP_TENANT_SQL_GUARD`: `enforce` in every test run, `log` by default elsewhere) refuses unproven or cross-tenant SQL and the CI guard checks every SQL literal, with an allow-list that names each exception and its reason (6.4). Composite `(tenant_id, x)` keys make cross-tenant references impossible in the schema.
- **No raw SQL from users:** filters and reports compile from whitelisted metadata.
- **Expressions are parsed,** never `eval`'d (frontend and backend).
- **Module trust:** only first-party code runs in-process. Third-party code runs as remote modules or in the script sandbox. On the hosted multi-tenant service only first-party or vetted, signed modules are installed in-process, because in-process code can read every tenant's data (9.15).
- **Secrets:** stored in a secrets manager and passed as environment variables, never in metadata or module YAML.
- **Signed webhooks** with timestamps for replay protection, both directions.
- **Rate limiting** per user, tenant, and service account.
- **The auth sidecar is the only identity provider:** no token issuer, signing keys or password storage in the engine; they live in the BetterAuth sidecar and its own identity database. The engine's only credential store is hashed personal API keys (15.1).
- **`ctx.sudo()`** usage is audited.
- **Dependency scanning** for Python and npm packages in CI.

---

## 24. Performance and Scaling

| Concern              | Approach                                                                                  |
| -------------------- | ----------------------------------------------------------------------------------------- |
| Metadata overhead    | Compiled and cached per tenant; ETag on the frontend                                      |
| Large lists          | Keyset pagination, indexes on `(tenant_id, <sort field>)`, only requested fields selected |
| Custom field filters | Per-tenant partial expression indexes on JSONB paths                                      |
| Heavy reads          | Read replica for reports and exports; no OLAP store until the thresholds of 18 are met    |
| Aggregates           | Materialized views refreshed by a scheduled worker job                                    |
| Slow side effects    | Async handlers and jobs, never in the request                                             |
| Hot counters         | Naming series counters in their own rows, short row locks                                 |
| API scaling          | Stateless FastAPI instances behind a load balancer                                        |
| Worker scaling       | Separate worker pools per queue (`long` isolated from `events`)                           |
| Big tenants          | Dedicated database tier, same codebase                                                    |

**Targets to validate in the proof of concept:** list endpoint p95 under 200 ms at 1M rows per entity; document save p95 under 300 ms including hooks.

---

## 25. Worked Example: Building a Module End to End

**Goal:** a `quality` module that adds Quality Inspections, requires an inspection before certain stock receipts are submitted, and shows inspection status on the Stock Entry form. It extends `inventory` without modifying it.

### Step 1: Manifest

```yaml
# modules/quality/module.yaml
name: quality
title: Quality Management
version: 1.0.0
python_package: erp_quality
frontend_package: "@justerp/module-quality"
depends:
  - core >=1.0
  - inventory >=1.4
```

### Step 2: Entity

```python
# modules/quality/src/erp_quality/definitions/quality_inspection.py
class QualityInspection(Entity):
    table = "quality.quality_inspection"
    submittable = True
    naming = Naming(series="QI-.YYYY.-.#####")

    item = Link("inventory.Item", required=True, in_list_view=True)
    reference = Link("inventory.StockEntry", required=True)
    inspected_by = Link("core.User", default="$user.id")
    result = Select("Pending", "Accepted", "Rejected", default="Pending", in_list_view=True)
    remarks = Text()
```

### Step 3: Patch inventory's Item entity and Stock Entry form

```yaml
# modules/quality/metadata/patches/item.yaml
target: inventory.Item
add_fields:
  - {
      name: inspection_required,
      type: check,
      default: false,
      label: Inspection Required on Receipt,
    }
```

```yaml
# modules/quality/metadata/patches/stock_entry_form.yaml
target: inventory.StockEntry.form
operations:
  - op: insert_into
    ref: tab_details
    position: end
    element:
      section:
        id: sec_quality
        label: Quality
        children:
          - field: { id: f_quality_status, field: quality_status }
```

### Step 4: Migration

The tables come from the entity of step 2:

```bash
erp db revision quality   # writes modules/quality/migrations/0001_init.sql
```

`quality` depends on `inventory`, so its links to `inventory.Item` and `inventory.StockEntry` become foreign keys. The column that the patch of step 3 adds to Item goes at the end of the file. The command prints the statement, and `erp db check` fails until the column is there and is what the patch says:

```sql
ALTER TABLE inventory.item ADD COLUMN inspection_required BOOLEAN DEFAULT FALSE NOT NULL;
```

### Step 5: Hook on another module's entity

```python
# erp_quality/hooks.py
from erp_core.hooks import hook
from erp_core.errors import ValidationError


@hook("inventory.StockEntry", "before_submit")
async def require_accepted_inspection(doc, ctx):
    if doc.purpose != "Material Receipt":
        return
    for row in doc.items:
        item = await ctx.get("inventory.Item", row.item)
        if not item.inspection_required:
            continue
        accepted = await ctx.exists(
            "quality.QualityInspection",
            filters={
                "and": [
                    {"field": "reference", "op": "=", "value": doc.id},
                    {"field": "item", "op": "=", "value": row.item},
                    {"field": "result", "op": "=", "value": "Accepted"},
                    {"field": "docstatus", "op": "=", "value": 1},
                ]
            },
        )
        if not accepted:
            raise ValidationError(
                f"Row {row.idx}: {item.name} needs an accepted Quality Inspection."
            )
```

### Step 6: Computed field via controller mixin

```python
# erp_quality/controllers/stock_entry.py
from erp_core.controllers import extends, computed


@extends("inventory.StockEntry")
class StockEntryQuality:
    @computed("quality_status", fieldtype="data", label="Quality Status")
    async def quality_status(self):
        pending = await self.ctx.count(
            "quality.QualityInspection",
            filters={
                "and": [
                    {"field": "reference", "op": "=", "value": self.doc.id},
                    {"field": "result", "op": "=", "value": "Pending"},
                ]
            },
        )
        return "Inspections pending" if pending else "OK"
```

### Step 7: Custom action and route

```python
# erp_quality/api.py
from fastapi import APIRouter, Depends
from erp_core.deps import RequestContext, require_permission

router = APIRouter(tags=["quality"])


@router.post("/stock-entry/{entry_id}/create-inspections")
async def create_inspections(
    entry_id: str,
    ctx: RequestContext = Depends(require_permission("quality.QualityInspection", "create")),
):
    entry = await ctx.get("inventory.StockEntry", entry_id)
    created = []
    for row in entry.items:
        item = await ctx.get("inventory.Item", row.item)
        if item.inspection_required:
            qi = await ctx.insert(
                "quality.QualityInspection", {"item": row.item, "reference": entry.id}
            )
            created.append(qi.name)
    return {"created": created}
```

### Step 8: Frontend extension

```ts
// modules/quality/frontend/src/index.ts
import { defineFrontendModule } from "@justerp/engine";
import { CreateInspectionsButton } from "./widgets/CreateInspectionsButton";
import { QualityStatusBadge } from "./widgets/QualityStatusBadge";

export default defineFrontendModule({
  name: "quality",
  widgets: { "inventory.StockEntry.quality_status": QualityStatusBadge },
  // Shows on a draft of a material receipt; calls the route of step 7.
  slots: { "inventory.StockEntry.form.actions": CreateInspectionsButton },
  navigation: [
    { section: "Stock", label: "Quality Inspections", path: "/app/quality.QualityInspection" },
  ],
});
```

### Step 9: Register and install

```python
# erp_quality/__init__.py
from erp_core.modules import Module
from . import api, hooks
from .controllers import stock_entry  # registers the mixin


class QualityModule(Module):
    name = "quality"

    def register(self, ctx):
        ctx.routers.add(api.router, prefix="/quality")
        ctx.hooks.load(hooks)


module = QualityModule()
```

```bash
uv add ./modules/quality/backend
erp modules install quality
erp tenant enable acme quality
```

**Result:** Quality Inspections get full list/form/API/report support from metadata alone. Inventory gains a field, a form section, a computed status, a submit rule, and a button, with **zero changes to the inventory module's code**.

---

## 26. Roadmap

### Phase 0: Proof of concept (3 to 4 weeks)

- Tenancy (engine-scoped queries), JWT verification, engine transaction context
- Metadata for one entity (Customer) rendered by generic Form and List views
- One custom field added via UI, flowing to form, list, filter, and API
- **Exit criteria:** isolation tests pass; performance targets in Section 24 met with seeded data

### Phase 1: Framework core (3 to 5 months)

- Metadata compiler, customization layers, patch engine
- Module loader, migrations runner, CLI
- Controllers, hooks, mixins, outbox, worker, jobs
- Permissions (all four layers), naming series, audit, attachments
- Frontend renderer, widget/slot registries, Customize Form
- Odoo-style apps: manifest catalog fields, bridge modules (`auto_install`), Apps UI
- Distribution manifest and `erp build` (generated Dockerfiles, compose, lockfile)
- Modules as independent repositories: published platform wheels, packages and images, `erp module new`, `erp dist init`, `erp dev`, `erp test`, the `erp_core.testing` plugin
- **Exit criteria:** a second module extends the first using only patches, hooks, and slots

### Phase 2: First business modules (4 to 6 months)

- CRM, Sales, Purchasing, Inventory (stock ledger)
- Workflow engine, print formats, import/export, report builder
- Helm chart for Kubernetes deployment of the pilot tenant
- Public user and admin documentation
- **Exit criteria:** quote to delivery and purchase to receipt work end to end for a pilot tenant

### Phase 3: Accounting and finance (4 to 6 months)

- Chart of accounts, general ledger, invoices, payments, reconciliation, financial statements
- Tax engine interface and first country pack
- **Exit criteria:** books balance; trial balance, P&L, and balance sheet reconcile with source documents

### Phase 4: Ecosystem (ongoing)

- Remote module SDK and registration
- Public module developer documentation and SDK reference
- Runtime frontend module loading
- Automation rules, then sandboxed server scripts
- HR, manufacturing, projects, POS, more country packs

**Reality check:** a small team should expect 12 to 18 months before the platform matches the breadth people associate with "full ERP." The extensibility design is what lets that breadth grow without rewrites.

---

## 27. Decisions

Settled decisions come first, with the ADR where there is one. Open decisions follow.

### Decided

| Decision                 | Options                                                  | Decision                                                                                                                                                  |
| ------------------------ | -------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Frontend module loading  | Build-time vs runtime                                    | Build-time for self-hosted builds; runtime loading for the hosted service (9.15; ADR 0002, 0007)                                                          |
| Hosted-service modules   | Vetted first-party only vs a reviewed third-party tier   | First-party and vetted modules in-process; everything else as remote modules (9.15). Decided 1 Dec 2026                                                   |
| Queue backend            | Postgres queue vs Redis-based                            | Plain-Postgres queue behind `@job` (ADR 0008)                                                                                                             |
| Script sandbox runtime   | JS isolate service vs WebAssembly                        | WebAssembly, in a separate restricted runtime (10.8; ADR 0009). Decided 1 Dec 2026, issue #74                                                             |
| Child table storage      | Separate tables vs JSONB arrays                          | Separate tables (ADR 0004)                                                                                                                                |
| Report engine            | Query builder only vs add an OLAP store later            | Postgres + read replicas; the ADR names the load thresholds that would trigger an OLAP store (18, 24; ADR 0011). Decided 1 Dec 2026, issue #76            |
| Licensing of modules     | Proprietary vs open core                                 | Open core where everything is open: kernel and first-party modules are MIT, no proprietary tier (9.15; ADR 0010). Decided 1 Dec 2026, issue #75           |
| Module distribution      | Git and standard package indexes vs a hosted marketplace | Git, package indexes and a plain JSON module index first; marketplace later (9.15). Decided 1 Dec 2026                                                    |
| Tenant module data       | Delete on uninstall vs keep                              | Kept on disable and uninstall; purged only by a separate, confirmed, audited action, never automatically and with no grace-period timer (9.7). 1 Dec 2026 |
| Public API auth          | Personal API keys vs OAuth client credentials            | Personal API keys now (per user, tenant and permission scoped, revocable, hashed at rest); OAuth client credentials may come later (15.1; issue #104)     |
| API versioning           | `/api/v1` vs a new major or date-based versions          | Stay on `/api/v1` with no stability promise until production use; no v2 or date-based scheme yet (12)                                                     |
| Primary key type         | UUID v7 vs bigint                                        | UUID v7 (safe across tenants and remote modules; ADR 0005)                                                                                                |
| Module schemas           | Hand-written SQL vs generated from metadata              | Generated from the entity definitions, reviewed as SQL files, applied by the checksummed runner (6.3; ADR 0013). Issue #365                               |
| Entities made in the app | One shared table vs a table for each                     | One shared table with typed copies, in partitions by company (6.9; ADR 0016). Issue #564                                                                  |
| Shape of definitions     | YAML files vs Python classes                             | Python classes that only describe, with a lossless JSON form for `meta.*` and for definitions made in the app (7.3; ADR 0015). Issue #560                 |
| Identity data storage    | Schema of the main database vs its own database          | Its own database on the same instance, reached at run time by the sign-in service only, as `erp_auth` (15.1; ADR 0012). Decided 22 Dec 2026, issue #362   |

### Open

| Decision               | Options                                                | Recommendation                                                                                             |
| ---------------------- | ------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------- |
| Runtime module install | Module artifact format and store (wheel + OCI, signed) | Signed wheel plus a built frontend bundle in a module store; decide before the hosted service opens (9.15) |
| Dedicated tenant tier  | Database per tenant                                    | Design-compatible now, build when a customer needs it                                                      |
| Marketplace and review | Hosted marketplace and a module review process         | Needed only at public launch                                                                               |

---

_Note: pooler details (6.6) reflect PgBouncer as of late 2026; check its documentation before deployment._
