---
title: "Runbook: tenants"
sidebar_position: 1
---

# Runbook: tenant operations

Tenant commands run through `erp tenant` (verified via `erp tenant --help`).
Every command accepts `--database-url` (or `DATABASE_URL`, platform owner).

## Create

```bash
uv run erp tenant create demo --admin-email admin@example.com --with-sample-data
```

- `tenant` is the slug (lowercase, no spaces); `--admin-email` is **required**.
- `--with-sample-data` seeds the demo dataset. Seeding is recorded in
  `meta.tenant_sample_seed` and runs once per tenant; rerunning the command
  does not duplicate data. It runs on `DATABASE_URL`, like every other
  command.
- Tenant slugs are idempotent keys: creating an existing slug reports the
  existing tenant instead of duplicating it.

## Inspect

```bash
uv run erp tenant list                     # every tenant: slug, name, status
uv run erp tenant show demo                # modules, users, roles for one tenant
```

`show` is the first thing to run when a tenant reports a problem: it tells
you which modules are enabled and which roles exist before you touch anything.

`show` asks the sign-in service for the users' addresses. When the command runs
where `AUTH_INTERNAL_URL` is not set, name it with `--auth-internal-url`, as for
`create`.

## Suspend and reopen

```bash
uv run erp tenant suspend demo --reason "unpaid since May"
uv run erp tenant resume demo --reason "paid on 3 June"
```

What that does is in
[Suspending a company](/deployment/suspending-a-company). In the code: the
per-request check (`erp_core.db.require_open_membership`), the token claims, the
service accounts' claims, `erp_core.queue.read`, the outbox dispatcher and the
scheduler each leave a suspended tenant out. A job that must run all the same is
sent with `while_suspended`.

## Enable and disable modules

```bash
uv run erp tenant enable demo crm          # dependencies and auto-install bridges first
uv run erp tenant disable demo crm        # data is kept; re-enable restores access
```

Enable/disable is per tenant and never affects other tenants. See the
[modules runbook](modules.md) for install/upgrade, which is platform-wide.

## Delete (planned)

There is no `erp tenant delete` command yet. Per
[§9.7](/root/ARCHITECTURE#97-apps-odoo-style-module-management),
tenant-admin-initiated removal exports the tenant's data first and is subject
to a retention window before anything is destroyed. Until the command exists,
tenant removal is a manual, platform-owner-only operation: export, verify the
export, then delete — in that order.

## Database indexes

Every entity table carries the engine's default access-path indexes
(`(tenant_id, id)` for keyset paging, `(tenant_id, modified_at)` for the
default sort, one `(tenant_id, column, id)` per sortable `in_list_view` /
search column, one for the lists of a status and one for those of an owner; [ADR 0006](../adr/0006-index-management.md)). The
generated module migrations hold the first two and the index of every foreign
key; the metadata sync adds the rest, and skips a link that already has its
index.

### New indexes on a big tenant

A module migration builds an index with plain `CREATE INDEX` inside a
transaction (`CONCURRENTLY` cannot run in one), which blocks writes to the table
until the build ends. With large tables, run an upgrade whose migrations add
indexes in a quiet hour.

Stop the workers before an upgrade that changes a large table. While a worker
builds an index on it (see below), which can take an hour, an `ALTER TABLE` gives
up after 5 seconds and the upgrade fails, and everybody who reads or saves
records of that table waits for those seconds. A worker that stops gives its
build back at once, and goes on with it when it starts again.

The metadata sync does so only for tables up to 16 MB. For a larger one it
registers the index, and the worker builds it from the next night on (02:15 UTC),
one index at a time, while people go on working. The upgrade is complete before
that; only the lists the index is for stay slower until then. This shows what is
still missing:

```sql
SELECT m.index_name, m.build_after, m.build_attempts, m.build_claimed_until,
       m.build_error, i.indisvalid -- NULL: not there, false: being built or broken
  FROM core.managed_index m
  LEFT JOIN pg_index i ON i.indexrelid = to_regclass(m.index_name)
 WHERE m.build_after IS NOT NULL OR (m.kind = 'field' AND i.indisvalid IS NOT TRUE);
```

The build waits for transactions that are open when it starts. If one stays open
for an hour (a forgotten `idle in transaction` connection, a long backup), or the
table needs more than an hour, the worker logs the error `index ... was not
built`, writes it to `build_error`, and tries again after 2 nights, then after 4,
8 and so on. The broken index that is left (`indisvalid` is false) goes in the
next night. If the database goes away during a build, or the worker is killed,
the same happens, except that nothing is written to `build_error`, and no other
index is built until `build_claimed_until` has passed. Look for the open
transaction in `pg_stat_activity`. To build now,
or with more time than an hour, run this with `DATABASE_URL` set. It does nothing
while a worker builds, and the worker does nothing while this runs:

```python
import asyncio, os

import asyncpg
from erp_core.data import Component, acting_as
from erp_core.metadata.index_builds import build_waiting_indexes


async def main() -> None:
    connection = await asyncpg.connect(os.environ["DATABASE_URL"])
    try:
        with acting_as(Component.PLATFORM):
            print(await build_waiting_indexes(connection, at_once=True, seconds=4 * 3600))
    finally:
        await connection.close()


asyncio.run(main())
```

Do not build the index of a list or search column by hand under the engine's
name: the sync stops at an index that it did not make (`already exists and is
not engine-managed`) or that has other columns (`is not on the columns`).

### Custom-field indexes

Filters on tenant custom fields use per-tenant partial expression indexes
(named `<table>_cf_<field>`, cut short, then a digest and the whole tenant id;
`core.managed_index` says what each one belongs to), created explicitly by a
platform owner — never on the request path. The worker's daily maintenance job proposes
candidates and drops orphans; it never creates.

```sql
-- What the worker proposes (pending = waiting for an admin decision).
SELECT tenant_id, schema_name, table_name, field_name, est_rows, reason
  FROM core.custom_field_index_proposal WHERE status = 'pending';

-- Inspect one tenant's indexes.
SELECT short_name, field_name, fieldtype, created_at FROM core.managed_index
  WHERE kind = 'custom' AND tenant_id = 'a1b2c3d4-e5f6-7890-abcd-ef1234567890';

-- Raise one tenant's cap (default 20).
INSERT INTO core.custom_field_index_quota (tenant_id, max_indexes)
  VALUES ('a1b2c3d4-e5f6-7890-abcd-ef1234567890', 40)
  ON CONFLICT (tenant_id) DO UPDATE SET max_indexes = 40, updated_at = now();
```

Creating and dropping go through `erp_core.metadata.indexes` (formerly
SQL functions; issue #362), on a plain `DATABASE_URL` connection, acting
as the platform component. Creating fails when the field is not flagged
`in_filter`, the tenant is unknown, the quota is hit, or the field is a date,
datetime or time, which Postgres cannot index inside JSON. A failed request
leaves nothing behind. Writes to the table wait while the index is built, and a
second request waits for the first. The `ANALYZE` after it can take a minute on
a table with many such indexes, but nobody waits for it; if the log says it
failed, repeat the request. The connection must have no open transaction. If another transaction keeps the table in
use for more than 5 seconds, creating and dropping stop with "try again" and
change nothing; look for a long transaction in `pg_stat_activity` if it happens
repeatedly:

```python
import asyncio, os
from uuid import UUID

import asyncpg
from erp_core.data import Component, acting_as
from erp_core.metadata.indexes import drop_custom_field_index, ensure_custom_field_index

TENANT = UUID("a1b2c3d4-e5f6-7890-abcd-ef1234567890")


async def main() -> None:
    connection = await asyncpg.connect(os.environ["DATABASE_URL"])
    try:
        with acting_as(Component.PLATFORM):
            print(
                await ensure_custom_field_index(
                    connection, "crm", "customer", "tier", "data", TENANT
                )
            )
            # print(await drop_custom_field_index(connection, "crm", "customer", "tier", TENANT))
    finally:
        await connection.close()


asyncio.run(main())
```

Dropping is safe by construction: the helpers refuse unmanaged names, and
removing a field's `in_filter` flag makes the worker's next sweep drop the
orphan. When a tenant deletes the field, its index goes within a moment.

Indexes on numbers, flags and links created before 26 December 2026 (issue #482)
have an expression no query uses any more. Drop each and create it again; text
fields need nothing.
