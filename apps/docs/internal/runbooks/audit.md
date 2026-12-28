---
title: "Runbook: audit log and timeline"
sidebar_position: 1
---

# Audit log and timeline

Every write to a business table leaves exactly one row in
`audit.change_log`, in the same transaction (so a rolled-back write leaves
nothing, and a no-op update leaves nothing). The document timeline API
reads that log back with field-level permission filtering. See
[§19](/root/ARCHITECTURE#19-audit-versioning-and-compliance).

## What is audited

One row per inserted, updated or deleted row, with a JSON diff: inserts and
deletes carry the full row, updates `{"field": {"old": …, "new": …}}` over
the fields whose value changed. An update that changed only `modified_at`,
`modified_by` or `version` leaves no row. Values are rendered as Postgres'
`to_jsonb` renders them (`jsonb` nested, numbers exact). Every row carries
its `tenant_id`, `entity` (`schema.table`), `document_id` (the row's `id`,
`NULL` for a composite key), `actor` and `request_id`. The timeline hides
system columns when it reads the log back.

The audit is a **kernel write hook** (`erp_core.kernel.audit`, issue #357),
not a trigger: an after-write hook on every audited table writes the audit
rows of a statement batch with one `INSERT`, in the writer's transaction.
So it holds for every write through the engine's write layer
(`erp_core.data.writes`): the resource API, child rows, bulk writes,
`raw_write`, module code, the worker and the CLI. `actor` is the user of the
engine transaction and `request_id` the API request (`X-Request-ID`, taken
from the request when it is a short safe token, otherwise minted, and
echoed in the response). Both are Python context, never session settings.

Audited tables:

- every entity and child table in `meta.entity` (kernel and modules; read
  once per process by the first engine transaction, and registered as
  metadata sync and the compiler meet new ones, so a module installed at
  runtime is audited at once);
- the kernel's permission and membership tables: `core.role`,
  `core.user_role`, `core.user_permission`, `core.role_profile`,
  `core.role_profile_role`, `core.user_role_profile`,
  `core.module_profile`, `core.user_module_profile`, `core.doc_share`,
  `core.tenant_member`, `core.invitation`, `meta.customization`,
  `meta.permission`, `meta.record_rule`, and `core.tenant_asset` (its
  `data` bytes are left out of the diff);
- module tables that are not entities, declared with
  `sdk.audit_table(...)` (printing's format versions, print log and
  batches).

Rows without a `tenant_id` (global catalogue rows, `core.tenant`,
`core."user"`) have nothing to attribute and leave no row.

Foreign-key cascades (`ON DELETE CASCADE` / `SET NULL`) run in Postgres,
past the write layer, so the kernel audits them from the parent's delete:
it reads the cascading foreign keys from the catalogue and hooks the delete
of every parent whose cascade chain reaches an audited table. Before the
delete it reads the dependent rows (one locked query per table and batch)
and logs them as `delete` rows, or `update` rows of the nulled columns,
following the chain through unaudited tables (an identity user deleted
through the engine's write layer deletes `core."user"`, which deletes the
memberships). Examples: deleting a
role profile audits its bundle rows, assignments and derived grants;
deleting a user audits its memberships and grants and nulls `granted_by` on
grants it made; deleting a print format audits its versions and batches;
deleting a report nulls `report_run.report_id`. Not audited: what a report run
was made with and what its file shows (`reporting.run_content`), because the
history would keep it after the file is deleted. Not audited either: an account
deleted by the sign-in service (`apps/auth`, Better Auth `deleteUser`)
runs in its own process outside the engine, so the memberships and grants
its cascade removes leave no audit rows. Deleting a tenant
(`core.tenant`) is not audited: the whole tenant goes.

Not audited, because they bypass the write layer entirely: `COPY` loads
(the benchmark seed) and SQL run outside the engine.

## Append-only

A kernel before-write hook on `audit.change_log` refuses every delete
(`audit.change_log is append-only`) and every update
(`audit.change_log may only be updated by the anonymization service`),
except the anonymization scrub, which runs inside `sdk.audit_scrub()` and
may rewrite `diff` only (`audit.change_log updates may only rewrite the
diff`). There are no per-role grants behind it (one application role,
issue #362): the hook and the write layer are the rule. `compliance.anonymization_log` is append-only the same
way (a compliance write hook; deleting a run that has log rows is refused
too). CI bans raw writes (`tools/ci/check_raw_writes.py`).

## Monthly partitioning

`audit.change_log` is natively `RANGE`-partitioned on `created_at`, with
primary key `(id, created_at)` (the partition key must be in the key).
Partitions are named `change_log_YYYY_MM`; a `change_log_default`
partition catches any row dated outside the created range, so no insert
can ever fail for lack of a partition. Inspect with:

```bash
psql "$DATABASE_URL" -c '\d+ audit.change_log'
```

```sql
SELECT c.relname, pg_get_expr(c.relpartbound, c.oid) AS bounds
FROM pg_class c JOIN pg_inherits i ON i.inhrelid = c.oid
WHERE i.inhparent = 'audit.change_log'::regclass
ORDER BY 1;
```

Current layout (checked 2026-10-30): `change_log_2026_10` through
`change_log_2027_01` plus `change_log_default`.

## Retention: `AUDIT_RETENTION_MONTHS`

- Default `0` (unset, blank or garbage included): keep everything forever.
- Positive `N`: the maintenance job detaches and drops whole partitions
  older than the window (the newest `N` calendar months, the current one
  included, stay). Only whole old months go; the current month, future
  months and the default partition are never dropped. The months are those
  of UTC, and a new one counts from 12:00 UTC of its first day: then the month
  before is over everywhere.

Dropping a partition is DDL, not a row delete, so it does not pass the
append-only hook. It needs ownership of the table, which the one
application role holds: it runs the migrations, so it owns
`audit.change_log` and its partitions. That the request path never runs
this DDL is a code boundary: partition upkeep is the worker component's
work (`erp_core.data.components`, issue #362).

```sql
SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = 'audit.change_log'::regclass;
-- the application role (the DATABASE_URL user)
```

## Daily maintenance job

`audit.maintenance` (`@scheduled("0 3 * * *")`, queue `default`,
`erp_worker.maintenance`) runs once a day per the scheduler fan-out; the
work is tenant-independent and idempotent. In Python, over its **own
connection**, acting as the worker component (never the engine transaction
the runner hands it), it creates the current month and the next three (`change_log_YYYY_MM`, from
the database clock) plus the default partition when missing, then drops
expired partitions when retention is positive. It returns
`{"created": […], "dropped": […], "retention": N}` and logs the same.

## If a partition is missing or the job fails

1. List partitions with the query above. A missing current-month
   partition means the job has not run since the month turned (rows still
   land in `change_log_default`; nothing is lost).
2. Check the worker logs for `audit maintenance ensured …` lines, and that
   `AUDIT_RETENTION_MONTHS` is what you expect (`0` keeps forever).
3. Recover by running the job's function by hand on `DATABASE_URL`; it is
   idempotent and creates only what is missing:

   ```python
   import asyncio, os, asyncpg
   from erp_core.data import Component, acting_as
   from erp_worker.maintenance import ensure_partitions


   async def main() -> None:
       connection = await asyncpg.connect(os.environ["DATABASE_URL"])
       try:
           with acting_as(Component.WORKER):
               print(await ensure_partitions(connection, 3))
       finally:
           await connection.close()


   asyncio.run(main())
   ```

4. Never detach, drop or rename partitions by hand: retention drops whole
   partitions, so a hand-detached month silently escapes the policy. A
   partition created by hand as another role must be given to the
   application role (`ALTER TABLE audit.change_log_YYYY_MM OWNER TO justerp`,
   with your role's name), or retention cannot drop it.

## Timeline endpoint

`GET /api/v1/resource/{entity}/{id}/timeline?limit=50&cursor=…` — newest
first, keyset-paginated on `(created_at, id)`. `limit` defaults to 50
(1–200); an invalid cursor is a 400. Response:

```json
{
  "items": [
    {
      "id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
      "kind": "submitted",
      "action": "update",
      "actor": { "id": "… " },
      "at": "2026-10-30T12:04:11.123456+00:00",
      "changes": [{ "field": "docstatus", "label": "Status", "old": 0, "new": 1 }]
    }
  ],
  "next_cursor": "eyJhdCI6…"
}
```

`kind` is `created`, `updated`, `submitted`, `cancelled`, `amended`,
`deleted`, `comment` or `system` (lifecycle kinds come from `docstatus` transitions;
`amended` marks the new document's creation). Child-table rows appear with
a `child` marker (`{"entity", "field", "id"}`). Visibility rules:

- No read grant on the entity: 403. Document hidden by tenant scope or a
  record rule: 404, like a normal read.
- `changes` only contains fields readable at the caller's permlevel
  (`custom` is expanded to its own keys); system columns are never shown,
  and an update whose changes are all hidden is omitted, not emptied.
- `system` entries (actions `sudo` and `workflow_skip`) are visible only to the Tenant Admin role.
- Other tenants' rows are never visible (every audit query binds the caller's `tenant_id`).

Comments appear interleaved as `kind: "comment"` items carrying `body`,
`mentions` and an `edited` flag; deleted comments appear as tombstones
(`{"kind": "comment", "deleted": true}`) without body or mentions, so
removed text never leaks. Comment visibility follows the document:
anyone who may read it sees its comments (see
[Comments and mentions](../api/comments.md)).

Planned, not implemented: emails and attachments in the timeline
(`kind` stays an open set for them).
