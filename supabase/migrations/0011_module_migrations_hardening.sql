-- Harden meta.module_migrations (issue #6).
-- Forward-only (never edit 0001–0009).
--
-- The table is created by `erp modules install` (tools/erp-cli), not by a
-- migration, and was missing the catalog posture: no RLS, no policy, no
-- engine grants. It is a global install ledger (module, filename) with no
-- tenant data, so it gets the same treatment as the other global catalog
-- tables in 0006_metadata.sql: RLS enabled and forced, an engine-only
-- policy, engine DML, and no client grants. The new-table template in
-- tools/erp-cli/src/erp_cli/modules.py creates it hardened from now on;
-- this migration heals databases installed before that change. Guarded by
-- to_regclass because the CLI may not have created the table yet.
set lock_timeout = '5s';

do $$
begin
  if to_regclass('meta.module_migrations') is null then
    return;
  end if;

  alter table meta.module_migrations enable row level security;
  alter table meta.module_migrations force row level security;
  drop policy if exists engine_all on meta.module_migrations;
  create policy engine_all on meta.module_migrations
    for all to erp_engine using (true) with check (true);
  grant select, insert, update, delete on meta.module_migrations to erp_engine;
  revoke all on meta.module_migrations from public, anon, authenticated;
end $$;
