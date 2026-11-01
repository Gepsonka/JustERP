-- pgTAP: runtime frontend bundle catalog (issue #67, ARCHITECTURE.md §17.5).
--
-- `meta.frontend_bundle` is platform state like `meta.installed_module`:
-- RLS is enabled and forced, the engine role can only read it, client roles hold
-- no grants, and one row per module records the validated bundle the
-- serving route may hand out.
begin;
select plan(13);

select has_table('meta', 'frontend_bundle', 'frontend_bundle table exists');
select has_column('meta', 'frontend_bundle', 'module', 'module column exists');
select has_column('meta', 'frontend_bundle', 'version', 'version column exists');
select has_column('meta', 'frontend_bundle', 'entry', 'entry column exists');
select has_column('meta', 'frontend_bundle', 'integrity', 'integrity column exists');
select has_column('meta', 'frontend_bundle', 'files', 'files column exists');
select has_column('meta', 'frontend_bundle', 'navigation', 'navigation column exists');
select has_column('meta', 'frontend_bundle', 'key_id', 'key_id column exists');
select has_column('meta', 'frontend_bundle', 'manifest', 'manifest column exists');

select ok(
  (select count(*)::int from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'meta' and c.relname = 'frontend_bundle'
      and c.relrowsecurity and c.relforcerowsecurity) = 1,
  'RLS is enabled and forced on meta.frontend_bundle');

select table_privs_are('meta', 'frontend_bundle', 'anon', array[]::text[],
  'anon has no privileges on meta.frontend_bundle');
select table_privs_are('meta', 'frontend_bundle', 'authenticated', array[]::text[],
  'authenticated has no privileges on meta.frontend_bundle');

select table_privs_are('meta', 'frontend_bundle', 'erp_engine', array['SELECT'],
  'the engine role can only read meta.frontend_bundle (writes are owner-level jobs)');

select * from finish();
rollback;
