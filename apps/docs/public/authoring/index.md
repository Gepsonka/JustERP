---
title: "Build a module"
sidebar_position: 1
---

# Build a module

This guide builds, packages and ships a real module — **quality**, a small
quality-inspection tracker — from an empty directory to a deployed
distribution. Follow it top to bottom: every file is shown in full and every
command is copy-pasteable. The example is deliberately small, but it touches
every extension point a partner module needs: metadata (entity, views,
permissions), a migration, a lifecycle hook, a module router, a scheduled
job, and a frontend widget.

The guide is written against what the platform does today. Where the
architecture describes something that does not exist yet, the page says so
instead of documenting the plan — see [Not yet supported](#not-yet-supported).

## Prerequisites

- The JustERP repository checked out with its Python and Node toolchains
  installed (`uv sync`, `pnpm install`).
- A running local stack (`docker compose up -d --wait db rustfs`, `erp db migrate`
  and the API), because installing
  a module writes to the database. The commands below use the shared local
  database; nothing here touches production.
- The conventions in `ARCHITECTURE.md` §9 (modules), §10 (extension
  mechanisms) and §25 (the worked example this guide is based on).

Work in a scratch directory **outside** `modules/` while authoring — the
`modules/` folder is reserved for modules that ship with the platform:

```bash
mkdir -p ~/quality-guide && cd ~/quality-guide
```

## 1. Layout

A module is a directory with a fixed shape. The CRM module
(`modules/crm`) is the reference implementation:

```text
quality/
  module.yaml                  # manifest: name, version, dependencies
  metadata/
    views/quality_check.form.yaml
    views/quality_check.list.yaml
    permissions.yaml
  migrations/0001_init.sql      # forward-only; never edit after release
  demo/quality_checks.yaml      # optional sample rows (loaded with --with-sample-data)
  backend/                     # installable Python package (entry point)
    pyproject.toml
    src/erp_quality/__init__.py
    src/erp_quality/definitions/quality_check.py   # entities and tables
    src/erp_quality/api.py
  frontend/                    # optional UI package
    package.json
    src/index.ts
```

The definitions in `src/<package>/definitions/`, `metadata/views` and
`metadata/permissions.yaml` (and the optional `metadata/record_rules.yaml`) are
what the metadata compiler reads (`packages/erp-core/src/erp_core/metadata/sync.py`).
Entities check themselves, views are structurally checked, permissions and record
rules validate against
`schemas/permissions.schema.json` and `schemas/record_rules.schema.json`.

## 2. The manifest

`module.yaml` declares identity, versioning and dependencies. The schema is
`schemas/module.schema.json` — the fields below are the ones a partner
module needs:

```yaml
name: quality
title: Quality inspections
version: 0.1.0
license: Apache-2.0
python_package: erp_quality
frontend_package: "@justerp/module-quality"
depends:
  - core >=0.1
category: Operations
summary: Track quality inspections and inspection results.
description: >
  Records quality checks against received goods, with a validation hook
  that requires notes when a check is put on hold, plus a summary endpoint
  and a nightly reminder job.
icon: ClipboardCheck
navigation:
  - section: Operations
    label: Quality checks
    path: /quality/checks
    icon: ClipboardCheck
```

Rules that matter:

- `name` must match `^[a-z][a-z0-9_]*$` and is the module's identity
  everywhere: directory name, entry-point name, table-schema prefix,
  URL prefix `/api/v1/m/quality`.
- `version` is a free-form string, but upgrades are forward-only (see
  [Versions and upgrades](#versions-and-upgrades)): bump it for every
  change you ship.
- `depends` entries are PEP 440 requirements against other module names.
  Depending on `core` gives you naming series, audit fields and the base
  roles. Depending on `crm` (for example) would let your hooks and routers
  read `crm.Customer` — but every dependency must be installed before your
  module, so depend only on what you use.
- `python_package` / `frontend_package` are optional until you ship a
  backend / frontend package; `erp build` and the web discovery use them to
  find your code.
- `navigation` entries use Lucide icon names (`icon: ClipboardCheck`);
  the icon must exist in `lucide-react`. The web app draws the icons in its
  registry and a question mark for any other name; a module frontend adds
  more with `registerIcons`. An entry opens the list of an
  `entity` or a `path` of your own. Every entity without an entry gets an
  automatic one. If your page replaces the list of an entity, name both: the
  entry then opens the page, only people who may read the entity see it, and
  no second entry opens the plain list. `roles: [Tenant Admin]` shows an
  entry only to members with one of those roles. It filters the menu only:
  your routes must check access themselves. A module blocked by a member's
  module profile has no entries for that member.

Validate the manifest offline before going further:

```bash
uv run --all-packages --all-groups python - <<'EOF'
import yaml, jsonschema, json
manifest = yaml.safe_load(open("quality/module.yaml"))
schema = json.load(open("schemas/module.schema.json"))
jsonschema.validate(manifest, schema)
print("module.yaml is valid")
EOF
```

(Paths are relative to the repository root.)

## 3. The entity

`backend/src/erp_quality/definitions/quality_check.py`:

```python
from erp_core.definitions import Date, Entity, LongText, Naming, Select, Text


class QualityCheck(Entity):
    """One inspection of incoming goods."""

    table = "quality.check"
    label = "Quality check"
    submittable = True
    naming = Naming(series="QC-.#####")
    title_field = "title"
    search_fields = ["title", "result"]

    title = Text(required=True, in_list_view=True, in_filter=True)
    inspection_date = Date(required=True, in_list_view=True, in_filter=True)
    result = Select("pass", "fail", "hold", required=True, in_list_view=True, in_filter=True)
    notes = LongText()
```

- The class is the document type; the platform addresses it as the entity
  key `quality.QualityCheck` (`Module.Entity`).
- `table` is the physical table as `schema.table`. The schema is
  conventionally the module name; the migration creates it.
- `naming` is the naming series object: `series` is dot-separated parts
  with exactly one `#...#` counter run, optional `.YYYY.` / `.MM.` date
  tokens, and `{field}` interpolation (see
  `packages/erp-core/src/erp_core/naming.py`); `gap_free` is optional.
- `submittable = True` enables the draft → submitted lifecycle
  (`submit` / `cancel` actions with optimistic locking).
- Every field is an attribute, and its class is its type. [Entities and tables in
  Python](entities.md) lists the types and how to write everything else; see the
  [module definition reference](definition.md) for every field flag
  (`required`, `read_only`, `unique`, `default`, `depends_on`,
  `permlevel`, `allow_on_submit`, `in_list_view`, `in_filter`).

Tenant admins can add their own custom fields to this entity later without
any code change (the customization layer); your definition is the base they
extend. Custom fields appear in the per-tenant API document, not in your
module.

## 4. Views

One form and one list view, in `metadata/views/`. View types are `form`,
`list`, `kanban`, `calendar` and `report`. View keys read `Entity.type`
(`QualityCheck.form`); the sync prefixes the module. Layouts are lists
of container elements (`tab` → `section` → `field` on forms;
`table` → `column` on lists) with stable ids — never rename an element
id in place, because patches and customizations target it:

`metadata/views/quality_check.form.yaml`:

```yaml
view: QualityCheck.form
entity: quality.QualityCheck
type: form
layout:
  - tab: { id: tab_details, label: Details }
    children:
      - section: { id: sec_main, columns: 2 }
        children:
          - field: { id: f_title, field: title }
          - field: { id: f_inspection_date, field: inspection_date }
          - field: { id: f_result, field: result }
      - section: { id: sec_notes, label: Notes }
        children:
          - field: { id: f_notes, field: notes }
```

`metadata/views/quality_check.list.yaml`:

```yaml
view: QualityCheck.list
entity: quality.QualityCheck
type: list
layout:
  - table:
      id: tbl_quality_checks
      default_sort_field: modified_at
      default_sort_direction: desc
    children:
      - column: { id: c_title, field: title }
      - column: { id: c_inspection_date, field: inspection_date }
      - column: { id: c_result, field: result }
```

Below a `table` field, `column` elements choose the columns of its grid; see
[Child tables](../frontend/child-tables.md).

A `kanban` view boards records by a select or workflow-state field
(`group_by`), with `title_field`, a few `card_fields`, `badge_fields`, an
optional `column_order`, `show_empty` (columns with no cards stay visible
so they accept drops), and `card_limit` per column (each column pages
independently with `Load more`):

```yaml
view: Customer.kanban
entity: crm.Customer
type: kanban
layout:
  - kanban:
      id: kb_customers
      group_by: status
      title_field: customer_name
      card_fields: [email, phone]
      badge_fields: [status]
      column_order: [Lead, Active, Inactive]
      show_empty: true
      card_limit: 20
```

A `calendar` view places records with a `date` or `datetime` field on
month, week, and day views. `end_field` marks multi-day spans,
`title_field` labels events, and `color_by` tints the event dot from a
select field. Entities without a date field get no calendar:

```yaml
view: Task.calendar
entity: test.Task
type: calendar
layout:
  - calendar:
      id: cal_tasks
      date_field: due_date
      title_field: title
      color_by: priority
```

The web app renders these views from metadata — no frontend code is needed
for standard CRUD. Write a frontend package only when you need custom
widgets or slots (see [step 8](#8-the-frontend-optional-but-recommended)).

## 5. Permissions

`metadata/permissions.yaml` grants the entity rights to roles. Every
right is a flat boolean on the permission (`create`, `read`, `write`,
`delete`, `submit`, `cancel`, `export`, `print`, plus `if_owner` to scope
row rights to owned rows). Omitted rights are denied:

```yaml
permissions:
  - entity: quality.QualityCheck
    role: Tenant Admin
    permlevel: 0
    create: true
    read: true
    write: true
    delete: true
    submit: true
    cancel: true
    export: true
    print: true
  - entity: quality.QualityCheck
    role: Quality Manager
    permlevel: 0
    create: true
    read: true
    write: true
    delete: true
    submit: true
    cancel: true
    export: true
    print: true
  - entity: quality.QualityCheck
    role: Quality Inspector
    permlevel: 0
    create: true
    read: true
    write: true
    submit: true
    print: true
```

Give `print` to every role that works with a document. Printing asks for `read`
and `print` on the document and for no right on print formats, so without it
such a role has no Print button. `export` is for taking many records away at
once, and only for those who should.

Keep grants minimal: every right is a flat boolean on the permission
(`create`, `read`, `write`, `delete`, `submit`, `cancel`, `export`,
`print`, plus `if_owner` to scope row rights to owned rows). Omitted
rights are denied. The generic API enforces them on every request, and
the per-tenant OpenAPI document only lists operations the caller's roles
allow. Users with no grant on the entity do not see it at all.

If only administrators (Tenant Admin, Administrator, System Manager) may write
an entity, say in its definition whether
[service accounts](../administration/service-accounts.md) may use it:
`people_only: true` for records that configure the system, `people_only: false`
for plain data. Installing the module fails without that choice.

A child table (`is_child: true`) needs grants of its own: they decide who
may use the type and which of its fields show. Which rows a user sees is
not up to them: a row is visible exactly when the document it belongs to
is, whatever rule, owner grant or share decides that. Give the child type
the same grants as its parent, and hold it in a `table` field of at least
one entity, or nobody can read its rows.

## 6. The migration

The migration creates the module's tables. You do not write it: generate it
from the entity, then read it and commit it. The command needs a Postgres
server on which your role may create databases (it compares on a temporary
one):

```bash
uv run erp db revision quality   # writes modules/quality/migrations/0001_init.sql
```

```sql
CREATE SCHEMA IF NOT EXISTS quality;

CREATE TABLE quality."check" (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    -- ... the other platform columns ...
    title TEXT NOT NULL,
    inspection_date DATE NOT NULL,
    result TEXT NOT NULL,
    notes TEXT,
    CONSTRAINT check_pkey PRIMARY KEY (id),
    CONSTRAINT ck_check_result CHECK (result IN ('pass', 'fail', 'hold')),
    -- ...
);
-- ... and the platform indexes, with a unique (tenant_id, id)
```

The [definition reference](definition.md#database-schema) lists what each
field becomes and how to declare extra checks and indexes.

Migrations are forward-only: once one has shipped, never edit it. Change the
YAML and generate the next numbered file instead, and let `erp db check` prove
that the two agree:

```bash
uv run erp db revision quality -m add_inspector
uv run erp db check quality
```

The platform records a SHA-256 checksum per migration and refuses to run a
changed file.

The database does **not** filter rows by tenant (there is no row-level
security); your code scopes every query (see
[Tenant scoping](#tenant-scoping-required)). References still stay inside one
tenant: a `link` to your own module, the kernel or a module in `depends`
becomes a foreign key on `(tenant_id, <field>)`. A link to a module you only
`use` has none, because that module may be absent; the engine validates it.
Keep the expand/contract discipline for later changes: first add the new
column or table (expand), migrate data, then remove the old one in a later
migration (contract). Never rename or drop in the same migration that adds
its replacement.

## 7. The backend package

Backend code is an installable Python package that exposes the module
through the `erp.modules` entry-point group (exactly like `modules/crm`;
see its `pyproject.toml` and `src/erp_crm/__init__.py`).

`backend/pyproject.toml`:

```toml
[project]
name = "justerp-module-quality"
version = "0.1.0"
description = "JustERP quality module: inspection tracking"
requires-python = ">=3.12"
# Third-party libraries your backend imports live here.
# Workspace packages (`erp-core` and friends) are provided by the platform
# and are never listed. Only plain index requirements are accepted here
# (no URLs, VCS references, paths or option lines): the runtime installer
# refuses anything else. `erp build` installs each selected module's full
# locked closure — including transitive dependencies, pinned with hashes
# from the platform lock (no drift, none of an unselected module's); the
# lock records the closure and the license check covers it.
dependencies = []

[project.entry-points."erp.modules"]
quality = "erp_quality:module"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/erp_quality"]
```

`backend/src/erp_quality/__init__.py` — register a hook, a router and a
scheduled job:

```python
"""Quality module: inspection tracking."""

from __future__ import annotations

from typing import Any

from erp_core.errors import ValidationError
from erp_core.hooks import HookContext
from erp_core.jobs import scheduled
from erp_core.modules.registration import Module, RegistrationContext

from erp_quality.api import router

__all__ = ["QualityModule", "module", "require_notes_on_hold"]


async def require_notes_on_hold(doc: dict[str, Any], ctx: HookContext) -> None:
    """Hold results must explain why: block submit without notes."""
    if doc.get("result") == "hold" and not (doc.get("notes") or "").strip():
        raise ValidationError(
            "notes are required when a check is put on hold",
            field_errors=[{"field": "notes", "message": "required for hold"}],
        )


@scheduled("0 6 * * *", name="quality.nightly_reminder")
async def nightly_reminder(ctx: object) -> None:
    """Remind quality managers about open checks (runs daily 06:00)."""


class QualityModule(Module):
    """Quality module: registers hooks, routers and jobs."""

    name = "quality"

    def register(self, ctx: RegistrationContext) -> None:
        # Production wiring goes through ctx: the engine dispatches from
        # the frozen registry built here, not from global decorators.
        ctx.hooks.register(
            "quality.QualityCheck",
            "validate",
            require_notes_on_hold,
            priority=100,
        )
        ctx.routers.add(router)


module = QualityModule()
```

Notes on this file, because the signatures are exact:

- `ctx.hooks.register(entity, event, fn, priority=...)` is the production
  wiring: the engine dispatches from the frozen registry built by
  `register()`. The `@hook` decorator targets the global registry used
  in unit tests — decorating without registering leaves the hook
  silently inactive at runtime. Lower `priority` runs first; hooks on
  the same event chain until one raises, which blocks the transition.
  Hook functions are async — the platform calls them as
  `await fn(doc, ctx)`. A hook receives the document dict and raises to
  block the transition: raise `erp_core.errors.ValidationError` (mapped
  to HTTP 400 with the `errors` envelope) — any other exception escapes
  as a 500, so never raise bare `ValueError`.
- `@scheduled(cron, name=...)` takes the cron expression positionally
  and parses it eagerly — an invalid expression fails at import time.
- `ctx.routers.add(router)` without a prefix mounts the router at
  `/api/v1/m/quality`; pass `prefix="/v2"` for a versioned sub-path.

`backend/src/erp_quality/api.py` — a module router. Routers mount with
router-level auth, tenant, rate-limit and enablement guards, so each route
only declares its own grant:

```python
"""Quality module routers: ``GET /api/v1/m/quality/summary``."""

from __future__ import annotations

from typing import Annotated

from erp_core.deps import RequestContext, TransactionContext
from erp_core.permissions import require_permission
from erp_core.sdk import (
    EngineHandle,
    EngineRegistries,
    get_engine_registries,
    permission_bundle,
)
from erp_core.sdk.query import qualified, read_spec, record_clause
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

QUALITY_CHECK = "quality.QualityCheck"


class QualitySummary(BaseModel):
    """Open quality checks per result for the caller's tenant."""

    counts: dict[str, int] = Field(description="Documents per result value")
    total: int = Field(description="Documents visible to the caller")


router = APIRouter()


@router.get(
    "/summary",
    response_model=QualitySummary,
    summary="Open quality checks per result",
    operation_id="quality_check_summary",
)
async def quality_summary(
    ctx: Annotated[RequestContext, Depends(require_permission(QUALITY_CHECK, "read"))],
    tx: TransactionContext,
    registries: Annotated[EngineRegistries, Depends(get_engine_registries)],
) -> QualitySummary:
    """Count the checks the caller may see, per result."""
    engine = EngineHandle.for_request(ctx, tx, registries)
    bundle, _select_list = await read_spec(tx, engine.tenant_id, QUALITY_CHECK)
    # The filter every query needs: record rules, User Permissions, shares.
    clause, values = await record_clause(
        engine,
        await permission_bundle(engine, QUALITY_CHECK),
        bundle.spec,
        QUALITY_CHECK,
        "read",
        offset=1,
    )
    visible = f" AND {clause}" if clause is not None else ""
    rows = await tx.connection.fetch(
        f"SELECT result, COUNT(*) AS n FROM {qualified(bundle)}"
        f" WHERE tenant_id = $1 AND deleted_at IS NULL{visible} GROUP BY result",
        engine.tenant_id,
        *values,
    )
    counts = {str(row["result"]): int(row["n"]) for row in rows}
    return QualitySummary(counts=counts, total=sum(counts.values()))
```

This mirrors `modules/crm/src/erp_crm/api.py`, the reference router. The
engine helpers come from the module SDK (`erp_core.sdk` and its `query`
blocks), never from the API app (`erp_api`): see
[The module SDK](./sdk.md) for the full surface, and the CI guard that
rejects `erp_api` imports and private `erp_core` names under `modules/`.
`require_permission(entity, right)` rejects callers without the grant
(403); the tenant comes from the authenticated session, never from the
request body.

### Open a route to service accounts

A [service account](../administration/service-accounts.md) is an identity for a
program. It has scopes and no roles, and **every module route is closed to it**
until you open the route with `@allow_service_accounts`, under the route decorator:

```python
from erp_core.deps import allow_service_accounts


@router.get("/summary", response_model=QualitySummary)
@allow_service_accounts
async def quality_summary(...) -> QualitySummary: ...
```

Open a route only if it takes all its rights from the engine, as the example above
does:

- Make the engine with `EngineHandle.for_request(ctx, tx, registries)`. It carries
  the scopes of an account. An `EngineHandle(...)` built by hand from the roles of
  the request knows none, so an account sees nothing through it.
- Ask with `require_permission(entity, right)`, `permission_bundle` and
  `record_clause`. Scopes and limits then work without code of their own. A check
  for the name of a role always refuses an account.
- Leave routes for settings, or for what belongs to one person, closed.

Test an open route with an account too: with the scope, without it, and with a
limit to certain records.

### Tenant scoping (required)

Postgres does not isolate tenants: the engine does, and your module runs
inside the engine. **Every statement on a tenant table must carry
`tenant_id = <request tenant>` as a bound parameter.**

- Prefer `EntityStore` (metadata entities) or `TableStore` (plain module
  tables): they add the predicate for you (next section).
- Run raw SQL only on the transaction's connection, `tx.connection` (in a
  lifecycle hook, `tenant_ctx.connection`), a tenant-scoped
  `TenantConnection`, and anchor every tenant table in the statement:
  `alias.tenant_id = $1` with `tx.connection.tenant_id` bound to `$1`, a
  join to an anchored table, `USING (tenant_id)`, or an `INSERT` whose
  `tenant_id` comes from a parameter.
- Never open your own connection (`get_pool()`, `pool.acquire()`,
  `asyncpg.connect()`) or use `TenantConnection.unscoped`.
- Query only your own schema. Another module's rows come from the service
  it provides (`inventory.items`, `accounting.accounts`, ...) or the
  document operations; see
  [Data from other modules](./sdk.md#data-from-other-modules). CI fails on
  SQL that names another module's table.

```python
rows = await tx.connection.fetch(
    """
    SELECT c.id, c.title, count(f.id) AS findings
      FROM quality.check c
      LEFT JOIN quality.finding f ON f.tenant_id = c.tenant_id AND f.check_id = c.id
     WHERE c.tenant_id = $1 AND c.result = $2
     GROUP BY c.id, c.title
    """,
    tx.connection.tenant_id,
    "fail",
)
```

A SQL function your module ships that reads one tenant's rows takes the
tenant id as an argument and must be declared, once, at import time of the
code that calls it; calls must then pass the tenant as a bound `$n`:

```python
from erp_core.data import register_tenant_function

# quality.inspector_email(p_tenant_id uuid, p_user_id uuid)
register_tenant_function("quality.inspector_email", tenant_arg=0)

address = await tx.connection.fetchval(
    "SELECT quality.inspector_email($1, $2)", tx.connection.tenant_id, user_id
)
```

An undeclared schema-qualified function is refused, and so are functions
that run SQL from a string (`query_to_xml`, `dblink`, `crosstab`, ...).

This is enforced. In every pytest run (`ERP_TENANT_SQL_GUARD=enforce`, set
by the `erp_core` pytest plugin; production logs instead) the connection raises `TenantScopeError`
for a statement it cannot prove confined to the tenant, or one whose tenant
parameter is another tenant's id. In CI, `tools/ci/check_tenant_sql.py`
checks every SQL literal in your module statically. Write SQL the check can
prove; a statement that is scoped but cannot be proven (SQL assembled at
runtime) needs a reviewed entry with a reason in
`tools/ci/tenant_sql_allowlist.toml`.

### Tenant-scoped data access without hand SQL (`EntityStore`)

Custom logic — price lookups, posting rules, compliance helpers — used to
repeat the same tenant and soft-delete scoping by hand. Use
`erp_core.store.EntityStore` instead: it is bound to the compiled entity
metadata, so `WHERE` reuses the filter compiler and every query adds
`tenant_id` plus `deleted_at` filtering, UUID/Decimal coercion, and the
`version` optimistic-locking column automatically. It is not an ORM:
permissions, hooks, validation and naming stay in the generic API, and
genuinely complex SQL (reporting builders, ledger aggregations with joins)
stays raw.

Before (hand SQL, easy to forget a predicate):

```python
row = await connection.fetchrow(
    "SELECT price FROM sales.item_price"
    " WHERE tenant_id = $1 AND item = $2 AND currency_code = $3"
    " AND (valid_from IS NULL OR valid_from <= $4)"
    " AND (valid_until IS NULL OR valid_until >= $4)"
    " AND deleted_at IS NULL"
    " ORDER BY valid_from DESC NULLS LAST, id DESC LIMIT 1",
    tenant_id,
    item,
    currency,
    on_date,
)
price = Decimal(str(row["price"])) if row else None
```

After (no SQL, no `tenant_id`/`deleted_at` in the call):

```python
from erp_core.store import EntityStore

store = await EntityStore.for_entity(connection, "sales.ItemPrice", tenant_id=tenant_id)
row = await store.find_one(
    {
        "and": [
            {"field": "item", "op": "=", "value": str(item)},
            {"field": "currency_code", "op": "=", "value": currency},
            {
                "or": [
                    {"field": "valid_from", "op": "is_null"},
                    {"field": "valid_from", "op": "<=", "value": on_date.isoformat()},
                ]
            },
            {
                "or": [
                    {"field": "valid_until", "op": "is_null"},
                    {"field": "valid_until", "op": ">=", "value": on_date.isoformat()},
                ]
            },
        ]
    },
    order_by=["valid_from DESC NULLS LAST", "id DESC"],
)
price = row["price"] if row is not None else None  # already a Decimal
```

Reads and writes share the same shape:

```python
# One live row by id (foreign or soft-deleted ids read as None).
account = await store.find_by_id(account_id)

# Paged list in an explicit order (custom JSONB fields never sort).
rows = await store.find_many(
    {"field": "is_closed", "op": "=", "value": True},
    order_by=["-modified_at"],
    limit=50,
    offset=0,
)

# Patch with optimistic locking (409 on a stale version, 404 when missing).
updated = await store.update(row_id, {"title": "new"}, expected_version=row["version"])

# Soft-delete (sets deleted_at, bumps version; 404 for foreign ids).
await store.soft_delete(row_id)
```

Rules for the store:

- Pass the transaction's tenant-scoped connection (`tx.connection`) and its
  tenant; the store adds `tenant_id = $1` to every query it builds. That
  predicate is the isolation: the database does not filter by tenant.
- `where` is the same filter DSL as the generic list endpoint
  (`erp_core.filters`); unknown fields are a 400, values bind as
  parameters, tree operators stay tenant-scoped.
- `order_by` takes `"field"`, `"-field"` or `"field ASC|DESC
[NULLS FIRST|LAST]"` entries; several entries order by several keys.
- `insert` takes business columns plus custom fields only (`name` is
  required for non-child entities; allocate one with
  `erp_core.naming.allocate_name` first). Child rows need `parent_id` /
  `parent_field`. Engine columns (`tenant_id`, `version`, timestamps,
  `deleted_at`, `docstatus`) are never accepted.
- Plain module tables that are not metadata entities (no `meta.entity`
  row, e.g. `compliance.export_job`) use `TableStore` in the same module
  for the same tenant scoping without the entity parts; anything with a
  join, a CTE or a computed column stays raw SQL.

## 8. The frontend (optional but recommended)

The metadata renderer already covers CRUD. Add a frontend package when you
need a custom widget or a slot component, such as a button on a document. The web app
discovers frontends by scanning `modules/*/frontend/package.json`
(`apps/web/scripts/generate-modules.ts`), so the package must sit at
`frontend/` in the module directory:

`frontend/package.json`:

```json
{
  "name": "@justerp/module-quality",
  "version": "0.1.0",
  "private": true,
  "type": "module",
  "main": "./src/index.ts",
  "types": "./src/index.ts",
  "exports": {
    ".": "./src/index.ts"
  },
  "peerDependencies": {
    "@justerp/engine": "workspace:*"
  }
}
```

`frontend/src/index.ts` (typed exactly like this — the registry
rejects unknown slot names at startup, and the web typecheck rejects
untyped components):

```ts
import { defineFrontendModule } from "@justerp/engine";
import type { SlotProps, WidgetProps } from "@justerp/engine";

function ResultWidget({ value, onChange, readOnly }: WidgetProps): null {
  void value;
  void onChange;
  void readOnly;
  return null;
}

function QualityFooterTip(_props: SlotProps): null {
  return null;
}

export default defineFrontendModule({
  name: "quality",
  widgets: {
    // Custom widget for the result field on quality forms.
    "quality.QualityCheck.result": ResultWidget,
  },
  slots: {
    // Extra panel below the quality check form.
    "quality.QualityCheck.form.footer": QualityFooterTip,
  },
  navigation: [
    {
      section: "Operations",
      label: "Quality checks",
      path: "/quality/checks",
      icon: "ClipboardCheck",
    },
  ],
});
```

Widget keys are `module.Entity.field`; slot names carry the full entity
key (`quality.QualityCheck.form.footer`), following
`{entity}.form.actions|notices|footer`, `{entity}.list.toolbar|row_actions`,
`app.dashboard.widgets`, `app.header.actions` and `app.mobile.tabs`. The
[frontend API](../frontend/index.md#slot-names) says where each one shows and
what it receives. A name or key the app does not show is refused when the
module registers.

After adding or changing a frontend package, install it into the web
app so the import resolves, then regenerate the web index and check it
in:

```bash
pnpm --filter @justerp/web add <published-frontend-package>
# local development loop against this checkout:
# pnpm --filter @justerp/web add file:../../modules/quality/frontend
pnpm --filter @justerp/web build:modules
pnpm --filter @justerp/web build:modules --check
```

## 9. Install, enable, call

Author outside `modules/`; install into a checkout that has the module
under `modules/quality` (copy the directory there — the metadata compiler
reads it from the repository tree) and install the backend package into
the platform virtualenv:

```bash
cp -r ~/quality-guide/quality <repo>/modules/quality
uv pip install -e <repo>/modules/quality/backend --python <repo>/.venv/bin/python
```

Install the module (applies `migrations/*.sql` in order, records
checksums, syncs metadata), then enable it for a tenant:

```bash
uv run erp modules install quality
uv run erp tenant enable <tenant-slug> quality
```

`erp modules install` verifies every migration before applying any of
them; `erp tenant enable` flips the module on for one tenant without
touching others. Check what is installed:

```bash
uv run erp modules list
uv run erp metadata compile --check
```

`metadata compile --check` recompiles every module's metadata and fails on
drift — run it after every metadata edit.

Create a tenant first if you do not have one (local stack, with the auth
sidecar running; the CLI creates the admin user through its internal
listener on port 8002, while sign-in and token calls below use the public
listener on 8001 through the web origin):

```bash
export AUTH_INTERNAL_URL=http://127.0.0.1:8002
export AUTH_INTERNAL_SECRET=<auth-internal-secret>
export DATABASE_URL=<database-url>
uv run erp tenant create <tenant-slug> --admin-email admin@example.com \
  --password-stdin --modules quality <<<"<admin-password>"
```

Without `--password-stdin` the CLI generates a password and prints it
once. `metadata compile --check` below uses the same `DATABASE_URL`.

Then call the API with a JWT from the auth sidecar for a member of that
tenant (the `Authorization: Bearer <jwt>` header; the tenant comes from
the session, switch with `POST /api/v1/session/switch-tenant` and fetch a
new token). Sign in through the web origin and ask for a token:

```bash
curl -c jar -H "Origin: http://127.0.0.1:5173" -H 'Content-Type: application/json' \
  -d '{"email":"admin@example.com","password":"<admin-password>"}' \
  http://127.0.0.1:5173/auth/sign-in/email
curl -b jar http://127.0.0.1:5173/auth/token   # {"token":"<jwt>"}
```

```bash
curl -H "Authorization: Bearer <jwt>" \
  http://localhost:8000/api/v1/m/quality/summary
```

and the generic endpoints work for the new entity immediately:

```bash
curl -H "Authorization: Bearer <jwt>" -H 'Content-Type: application/json' \
  -d '{"title":"Incoming inspection","inspection_date":"2026-11-02","result":"pass"}' \
  http://localhost:8000/api/v1/resource/quality.QualityCheck
```

## 10. Test the module

There is no `erp test`. Modules are tested the way the platform tests
itself — with pytest:

- **Offline metadata tests** (no database): validate the manifest against
  `schemas/module.schema.json`, load the entities through
  `load_module_metadata`, compile it with `compile_module`, and assert on
  fields, views and permissions. The CRM module's
  `test_customer_meta.py` is the pattern to copy.
- **Unit tests on the in-memory SDK double** (no database, no API app):
  write business logic against `erp_core.sdk` and run it on
  `erp_core.testing.InMemoryDocuments` — tenant scoping, version locks and
  docstatus steps included. The CRM module's `test_crm_convert_unit.py` is
  the pattern; see [Testing without a database](./sdk.md#testing-without-a-database).
- **Database tests** (`pytest -m db`): install the module against the test
  database, exercise hooks, routers and jobs end to end, then uninstall.
  The CRM module's `test_crm_api.py` / `test_crm_customer.py` show the
  harness; keep database tests in the module's own `tests/` directory and
  build the app with `erp_core.testing.create_app()`, never by importing
  `erp_api`.

At minimum, assert that your entity compiles, your hook rejects the case
it guards, and your router is mounted under `/api/v1/m/<module>`. Add an
isolation test (`tests/test_<module>_isolation.py`): call every route with
tenant A's token against tenant B's ids and expect `404`. The tenant SQL
guard is on in every pytest run, so an unscoped query fails your tests.

## 11. Ship it

A distribution is a `justerp.deploy.yaml` file plus container images.
List the module with a source — the local path for development, a git
URL or a package for partners:

```yaml
apiVersion: justerp/v1
kind: Distribution
name: acme-quality
version: 0.1.0
platform: ">=0.1,<0.2"
modules:
  - name: core
    source: builtin
  - name: quality
    source:
      git: https://github.com/acme/justerp-module-quality.git
      ref: v0.1.0
defaults:
  enabled_for_new_tenants: [core, quality]
image:
  registry: ghcr.io/acme
  name: acme-erp
  platforms: [linux/amd64, linux/arm64]
```

Build and verify:

```bash
uv run erp build --manifest justerp.deploy.yaml --out dist/
```

`erp build` resolves each source, installs the backend package into the
image, and bundles the metadata, migrations and frontend. `ref` should be
a tag, never a branch: a distribution must rebuild byte-identically.

For a `package` source, publish the module's source package (sdist).
`erp build` doesn't take a wheel: it has only the Python code, while
`module.yaml`, `metadata/` and `migrations/` are needed, too. So for this
kind of source, `pyproject.toml` has to be next to `module.yaml`, with the
code in `src/`, as in `modules/crm`. Don't set
`[tool.hatch.build.targets.sdist]`: by default everything is packed that git
doesn't ignore, and a `packages` entry there leaves out most of it. If the
package has a `frontend/`, the web app is built from it; otherwise
`frontend_package` is installed from the npm registry.

A private `index` has to offer the build tool that `pyproject.toml` names, too:
pip needs `hatchling` to look at a source package, and takes it from the same
index. A package with a link that leads out of it is refused.

`erp build` and `erp modules install` stop when `module.yaml` names an entity,
in `provides.entities` or `navigation`, that the module doesn't define. So
name at least one: then a package without its definitions is noticed.

Out-of-tree modules (a `path`, `git` or `package` source outside the
platform workspace) carry one constraint: every third-party library they
import must already be pinned in the platform lock, because the build
resolves each dependency against it and fails loudly otherwise. Add the
library to the platform (a first-party module or an explicit platform
dependency) or vendor a wheel of your own into the module package. The
lock constraint also pins transitive versions, so an out-of-tree module
cannot drift the shared environment at build time — and at runtime the
installer refuses anything the lock does not know.

## Versions and upgrades

- Bump `version` in `module.yaml` (and the backend `pyproject.toml`) for
  every change you ship.
- Schema changes are new numbered migrations (`0002_*.sql`, ...), generated
  with `erp db revision`. Never edit a shipped migration: the checksum ledger rejects changed files,
  and existing installations already applied the old content.
- Changes without a column (labels, views, permissions) need no migration —
  `erp modules upgrade quality` re-syncs them. Metadata sync is
  authoritative: entities, views or permissions removed from the module are
  deactivated for every tenant.
- `depends` ranges (e.g. `crm >=0.3`) are resolved at install time; widen a
  range only after testing against the newer dependency.

## Lifecycle hooks

Seed per-tenant data with `on_install`, migrate it with `on_upgrade`.
The activation service runs `on_install` once per tenant on first
enable, inside the same transaction that inserts the
`meta.tenant_module` rows: a failing hook rolls the whole enable back
naming the module (problem+json on the API, non-zero exit on the CLI).
`on_upgrade(tenant_ctx, from_version)` runs once per enabled tenant
after `erp modules upgrade` moves the version, one transaction per
tenant, reporting per-tenant success or failure.

```python
class QualityModule(Module):
    name = "quality"
    # Re-enabling a disabled module keeps its data and skips on_install.
    # Set this to run the hook again when the tenant re-enables.
    reinstall_on_enable = False

    async def on_install(self, tenant_ctx):
        # Idempotent and tenant-scoped: filter every write by tenant_ctx.tenant_id.
        await tenant_ctx.connection.execute(
            "insert into quality.uom (tenant_id, name) values ($1, 'piece') on conflict do nothing",
            tenant_ctx.tenant_id,
        )

    async def on_upgrade(self, tenant_ctx, from_version: str):
        if from_version < "0.2.0":
            await tenant_ctx.connection.execute(
                "update quality.check set result = 'pass' where tenant_id = $1 and result = 'ok'",
                tenant_ctx.tenant_id,
            )
```

Rules: hooks must be idempotent (a retried upgrade re-runs them) and
tenant-scoped (never read or write another tenant's rows). The hook
gets the enable/upgrade transaction's tenant-scoped connection
(`tenant_ctx.connection`); bind `tenant_ctx.tenant_id` in every statement,
as above. The [tenant scoping](#tenant-scoping-required) rules and guards
apply.

## Not yet supported

Honest limits you will hit, so you can plan around them instead of
discovering them late:

- **No module patches from YAML.** You can extend another module's
  entity or view with the patch engine, but today the only authoring path
  is inserting rows into `meta.patch` with SQL; modules cannot ship
  `patches.yaml` files yet. Cross-module logic (hooks, routers, jobs on
  another module's entity) works fine — metadata patching does not.
- **Remote modules are not installable yet.** The deploy manifest accepts
  `remote_modules: [{url}]` and the SDK validates manifests and webhook
  signatures, but there is no `register-remote` flow, no validation
  webhooks and no managed entities — see
  [Remote modules](../remote-modules/index.md).
- **No tenant-authored server scripts.** Sandboxed server scripts are a
  later phase (`ARCHITECTURE.md` §10.8); all logic ships in your backend
  package.
- **`@computed` fields are reserved.** The decorator exists but nothing
  reads it yet; compute derived values in a `before_validate` hook or in
  the router instead.
