-- Complete the version-bump backfill for tables created by migrations (issue #274 follow-up).
--
-- 0056 backfilled `bump_version` by walking `meta.entity`. On a fresh
-- install that table is still empty while migrations run (module and
-- kernel metadata is synced afterwards), so entity tables created by
-- earlier migrations (`core.company`, `core.comment`,
-- `core.user_view_settings`, ...) never got the trigger, and `version`
-- (the ETag and If-Match guard, §11) could stay put after a raw-SQL
-- content change on exactly those tables. An incrementally migrated
-- database had the rows in `meta.entity` and was fine, which is how the
-- gap went unnoticed.
--
-- Discover entity tables from the catalog instead: every table wired by
-- `core.apply_entity_standards` carries its `ix_<table>_tenant_id` index.
-- Add the trigger
-- wherever it is missing, on tables that actually have the columns the
-- trigger function writes (`version`, `modified_at`) and are not ledger
-- entry tables (those keep only `ledger_immutable`). Idempotent: tables
-- that already carry the trigger are skipped. Forward-only.
set lock_timeout = '5s';

do $$
declare
  r record;
begin
  for r in
    select n.nspname as schema_name, c.relname as table_name
    from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where c.relkind = 'r' and not c.relispartition
      and exists (
        select 1 from pg_class i
        where i.relnamespace = c.relnamespace and i.relkind = 'i'
          and i.relname = 'ix_' || c.relname || '_tenant_id')
      and not exists (
        select 1 from pg_trigger g
        where g.tgrelid = c.oid and g.tgname in ('bump_version', 'ledger_immutable')
          and not g.tgisinternal)
      and exists (
        select 1 from pg_attribute a
        where a.attrelid = c.oid and a.attname = 'version'
          and a.attnum > 0 and not a.attisdropped)
      and exists (
        select 1 from pg_attribute a
        where a.attrelid = c.oid and a.attname = 'modified_at'
          and a.attnum > 0 and not a.attisdropped)
    order by n.nspname, c.relname
  loop
    execute format(
      'create trigger bump_version before update on %I.%I
         for each row execute function core.bump_version_on_change()',
      r.schema_name, r.table_name);
  end loop;
end;
$$;
