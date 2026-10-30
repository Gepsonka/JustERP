-- Track module migration checksums (issue #19, ARCHITECTURE.md §9.5).
-- Forward-only (never edit 0001–0017).
--
-- Adds a nullable SHA-256 ``checksum`` to ``meta.module_migrations``. Nullable
-- on purpose (expand): rows applied before checksums existed have no recorded
-- hash, so the next ``erp modules install/upgrade`` adopts the current file's
-- hash for them instead of failing. Only a hash recorded by a previous run
-- that no longer matches the file is treated as tampering. Line-ending
-- changes count as edits: the hash covers the raw file bytes, normalized
-- nothing. Manual rollback: alter table meta.module_migrations drop column
-- checksum.
set lock_timeout = '5s';

do $$
begin
  if to_regclass('meta.module_migrations') is null then
    return;
  end if;

  alter table meta.module_migrations
    add column if not exists checksum text;

  alter table meta.module_migrations
    drop constraint if exists ck_module_migrations_checksum;
  alter table meta.module_migrations
    add constraint ck_module_migrations_checksum
    check (checksum is null or checksum ~ '^[0-9a-f]{64}$');

  comment on column meta.module_migrations.checksum is
    'SHA-256 (hex) of the migration file bytes at apply time. Null only for '
    'rows applied before checksums (issue #19); the next installer run adopts '
    'the current file hash. A recorded hash that stops matching its file is '
    'tampering and blocks the whole install.';
end $$;
