---
title: "Runbook: migrations"
sidebar_position: 1
---

# Runbook: migrations

Two migration streams, one rule: **forward-only**. Never edit a file that has
already applied anywhere shared; add a new numbered file instead.

## Platform migrations (`supabase/migrations/`)

- Files `0001_*.sql` through `0018_*.sql` create schemas, standard-column
  helpers, tenancy, metadata, queues, permissions, and the checksummed module
  ledger. They apply database-wide, not per tenant.
- Apply locally **(not run here)** with `supabase migration up`. CI applies
  them with `supabase db start` plus `supabase migration up --local`
  (see the `db` job in `.github/workflows/tests.yml`).
- pgTAP coverage lives in `supabase/tests/*.sql` and runs with
  `supabase test db`.
- New platform migration: add the next `NNNN_name.sql`, following
  expand/contract below. Platform files have no checksum ledger, so a bad
  platform migration can only be fixed by another migration.

## Module migrations (`modules/<name>/migrations/`)

- Applied by `uv run erp modules install <name>` (or `--all`, dependency
  order) and `uv run erp modules upgrade [--all]`. Install also syncs the
  module's YAML into `meta.*`; both steps are idempotent.
- Every applied file is recorded in `meta.module_migrations`
  `(module, filename, checksum, applied_at)` with the SHA-256 of the raw file
  bytes. Install verifies every targeted module **before** applying anything.
- New module migration: add the next `NNNN_*.sql` to the module's
  `migrations/` directory (filename order is apply order), then run
  `erp modules upgrade <name>`.

## Expand/contract

Migrations must stay backward compatible with the previous release, because
old code keeps serving while the new schema rolls out
([§9.6](/root/ARCHITECTURE#96-versioning-rules)):

- Release N may add tables, nullable columns, and indexes.
- Renames, drops, type changes, and new `NOT NULL` constraints are split:
  release N adds the new shape and writes both, release N+1 removes the old one.
- Destructive-statement detection in `erp modules upgrade --check`
  ([§9.6](/root/ARCHITECTURE#96-versioning-rules)) is **planned, not
  implemented** — the current `erp modules upgrade` has no `--check` flag.
  Until it exists, review destructive statements by hand.

## When a checksum error appears

`MigrationChecksumError` names the module, the file, and both checksums
(recorded vs current). It means a migration file changed after it applied:

1. Do **not** "fix" it by editing the file again. Restore the exact bytes
   whose SHA-256 matches the recorded checksum (from version control history).
2. Put the intended change in a **new** numbered migration file instead.
3. Run `erp modules upgrade <name>` and confirm the new file applies.
4. If the tampered file applied only on a local database that no other
   environment shares, you may reset that database — but never `supabase db
reset` on the shared local database.

## Upgrade tests in CI

The `upgrade` CI job ([contributing guide](../contributing/upgrade-tests.md))
installs scratch modules at v1, adds every customization kind, upgrades to
v2, and compares compiled metadata before/after. A red upgrade diff after a
migration change means the migration broke a customization path: read the
diff per the guide before touching the migration.

## Never reset a shared database

`supabase db reset`, `supabase stop`, and anything that wipes the local
database affect every agent and developer sharing the stack. If your change
needs a stack restart (for example a `supabase/config.toml` change), stop and
say so in your report instead of doing it.

## Table-wide backfills

A platform migration that loops over every entity table (for example
`0056_version_bump_trigger.sql`, which installs a trigger on each one)
takes brief table-level DDL locks table by table. On a hosted database
with live traffic, apply it in a low-traffic window: concurrent writes
to a table wait behind its lock for milliseconds, and the migration holds
no long transaction across tables (each `CREATE TRIGGER` commits with the
migration's own transaction scope). Fresh installs are unaffected — new
tables carry the trigger from `core.create_entity_table` directly.
