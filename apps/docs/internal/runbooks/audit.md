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

One row per `INSERT`, `UPDATE` or `DELETE`, with a JSON diff of the changed
fields (`{"field": {"old": …, "new": …}}`; inserts and deletes carry the
full row). System columns (`tenant_id`, `modified_at`, `modified_by`,
`version`, `deleted_at`) are excluded from diffs. `actor` comes from
`app.user_id`, and every row carries a `tenant_id` — the column is `NOT
NULL`, so a write with no tenant context (for example a catalog sync
outside a request) leaves no row instead of an unattributable one.

Triggers are installed by `core.create_entity_table` on every entity table,
plus the permission and membership tables (verified with
`SELECT DISTINCT event_object_schema || '.' || event_object_table FROM
information_schema.triggers WHERE trigger_name = 'audit_change'`):

- `core.role`, `core.user_role` (membership changes)
- `meta.permission`, `meta.record_rule`, `meta.customization`
  (tenant-scoped customization layer)
- every entity table (`core.company`, `crm.customer`, …)

Pure-global identity tables have no `tenant_id` to attribute and are
skipped: `core.tenant`, `core."user"`, `core.platform_admin`. The trigger
also skips tenant-less catalog rows (`meta.permission`, `meta.record_rule`
written by module sync), so module syncs never break.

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
- Positive `N`: `audit.drop_expired_partitions(N)` detaches and drops whole
  partitions older than the window. Only whole old months go; the current
  month and the default partition are never dropped.

Both functions are `SECURITY DEFINER` with a fixed `search_path` and are
granted only to `erp_worker` — the engine (request path) keeps `SELECT` +
`INSERT` on the log and is denied both functions, so history stays
append-only for it:

```sql
SELECT has_function_privilege('erp_engine', 'audit.ensure_partitions(int)', 'EXECUTE');
-- f
```

## Daily maintenance job

`audit.maintenance` (`@scheduled("0 3 * * *")`, queue `default`) runs once
a day per the scheduler fan-out; the work is tenant-independent and
idempotent. It calls `audit.ensure_partitions(3)`, then drops expired
partitions when retention is positive, over its **own worker-role
connection** (never the engine connection the runner hands it). It returns
`{"created": […], "dropped": […], "retention": N}` and logs the same.

## If a partition is missing or the job fails

1. List partitions with the query above. A missing current-month
   partition means the job has not run since the month turned.
2. Check the worker logs for `audit maintenance ensured …` lines, and that
   `AUDIT_RETENTION_MONTHS` is what you expect (`0` keeps forever).
3. Recover by running the (write) function by hand as the worker role or
   platform owner: `SELECT audit.ensure_partitions(3);` — it is idempotent
   and creates only what is missing.
4. Never detach, drop or rename partitions by hand: retention drops whole
   partitions, so a hand-detached month silently escapes the policy.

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
- `system` (sudo) entries are visible only to the Tenant Admin role.
- Other tenants' rows are never visible (every audit query binds the caller's `tenant_id`).

Comments appear interleaved as `kind: "comment"` items carrying `body`,
`mentions` and an `edited` flag; deleted comments appear as tombstones
(`{"kind": "comment", "deleted": true}`) without body or mentions, so
removed text never leaks. Comment visibility follows the document:
anyone who may read it sees its comments (see
[Comments and mentions](../api/comments.md)).

Planned, not implemented: emails and attachments in the timeline
(`kind` stays an open set for them).
