---
title: "Runbook: migrations"
sidebar_position: 1
---

# Runbook: migrations

Two migration streams, one rule: **forward-only**. Never edit a file that has
already applied anywhere shared; add a new numbered file instead.

## Platform migrations (`db/migrations/`)

- Files `0001_*.sql` through `0018_*.sql` create schemas, standard-column
  helpers, tenancy, metadata, queues, permissions, and the checksummed module
  ledger. They apply database-wide, not per tenant.
- `erp db migrate` applies them in filename order on any Postgres 17 (only
  pgcrypto is needed), each file in its own transaction under an advisory
  lock, and records it in `migrations.platform_migrations` (version, name,
  SHA-256 checksum, applied_at). A file whose bytes changed after it was
  applied stops the run before anything is applied, like module migrations.
  `erp db status` lists applied, pending, changed and missing files. CI,
  the compose `migrate` service and the Helm `migrate` hook all run it (see
  the `db` job in `.github/workflows/tests.yml`).
- pgTAP coverage lives in `db/tests/*.sql` and runs with `erp db test`
  (`pg_prove` from `PATH`, or in the `db/Dockerfile` image).
- New platform migration: add the next `NNNN_name.sql`, following
  expand/contract below. A bad platform migration can only be fixed by
  another migration.
- Pre-release exception (epic #329): until the first `v*` tag, historical
  platform migrations may be edited; development databases are then
  recreated with `erp db reset` (local hosts only).

## Module migrations (`modules/<name>/migrations/`)

- Applied by `uv run erp modules install <name>` (or `--all`, dependency
  order) and `uv run erp modules upgrade [--all]`. Install also syncs the
  module's YAML into `meta.*`; both steps are idempotent.
- Every applied file is recorded in `meta.module_migrations`
  `(module, filename, checksum, applied_at)` with the SHA-256 of the raw file
  bytes. Install verifies every targeted module **before** applying anything.
- New module migration: change the entity YAML, then generate the file
  ([ADR 0013](../adr/0013-generated-module-schemas.md)):

  ```bash
  uv run erp db revision crm -m add_tax_office   # writes modules/crm/migrations/0002_add_tax_office.sql
  uv run erp db check                            # metadata and migrations agree (CI runs it)
  uv run erp modules upgrade crm
  ```

  Both commands build a scratch database next to the one `DATABASE_URL` names
  (`<database>_schema_<hex>`, dropped at the end), so the role needs
  `CREATEDB`; your own database is not touched. An interrupted run (Ctrl-C,
  `SIGTERM`) drops it too. A run that was killed (`SIGKILL`, a crashed machine)
  leaves it behind. To remove leftovers, make sure no `erp db` command is
  running, then:

  ```bash
  psql "$DATABASE_URL" <<'SQL'
  SELECT format('DROP DATABASE %I', datname) FROM pg_database
   WHERE datname ~ ('^' || left(current_database(), 40) || '_schema_[0-9a-f]{8}$') \gexec
  SQL
  ```

- Review the file before committing it. `REVIEW` comments at the top name what
  a generator cannot decide: a rename shows up as a drop plus an add, a new
  NOT NULL column needs its rows filled first, a type change may need `USING`, and existing rows may break a narrower option
  list or a new unique index, check or foreign key. Edit the file, remove the
  comment, then run `erp db check` again: it fails while a `REVIEW` comment is
  left. For a data migration without a
  schema change, `erp db revision <module> -m <what> --empty` writes an empty
  file.
- Modules listed in `HAND_WRITTEN_MODULES`
  (`tools/erp-cli/src/erp_cli/schema.py`) are not generated yet (issue #365,
  part 2): add the next `NNNN_*.sql` by hand. The same runner applies both
  kinds.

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
   environment shares, you may reset that database (`erp db reset`) — but
   never one that others use.

## Upgrade tests in CI

The `upgrade` CI job ([contributing guide](../contributing/upgrade-tests.md))
installs scratch modules at v1, adds every customization kind, upgrades to
v2, and compares compiled metadata before/after. A red upgrade diff after a
migration change means the migration broke a customization path: read the
diff per the guide before touching the migration.

## Never reset a shared database

`erp db reset` and anything that drops or wipes a database affect everyone
who uses it, and stopping or resetting the shared local Postgres instance
affects every database in it. Recreate only your own database. If your change
needs a change to the shared services (for example `db/Dockerfile`), stop and
say so in your report instead of doing it.

## Table-wide backfills

A platform migration that loops over every entity table (for example
`0024_entity_indexes.sql`, which re-applies the entity standards to each)
takes brief table-level DDL locks table by table. On a hosted database
with live traffic, apply it in a low-traffic window: concurrent writes
to a table wait behind its lock for milliseconds, and the migration holds
no long transaction across tables (each `CREATE TRIGGER` commits with the
migration's own transaction scope). Fresh installs are unaffected — new
tables carry the trigger from `core.create_entity_table` directly.
