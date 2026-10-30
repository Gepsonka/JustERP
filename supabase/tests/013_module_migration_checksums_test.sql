-- pgTAP: module migration checksums (issue #19, ARCHITECTURE.md §9.5).
-- The ledger keeps its engine-only posture; the new checksum column is
-- nullable (adopt-on-next-run for pre-checksum rows) and constrained to
-- SHA-256 hex when present.
begin;
select plan(11);

select has_table('meta', 'module_migrations', 'module_migrations exists');
select has_pk('meta', 'module_migrations', 'ledger keyed by (module, filename)');
select has_column('meta', 'module_migrations', 'checksum', 'checksum column exists');
select col_is_null('meta', 'module_migrations', 'checksum',
  'checksum is nullable for pre-checksum rows (adopt, not fail)');

select is(
  (select relrowsecurity and relforcerowsecurity from pg_class
    where oid = 'meta.module_migrations'::regclass),
  true, 'module_migrations has RLS enabled and forced');

select table_privs_are('meta', 'module_migrations', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine owns module_migrations');
select table_privs_are('meta', 'module_migrations', 'anon',
  array[]::text[], 'anon has no privileges on module_migrations');
select table_privs_are('meta', 'module_migrations', 'authenticated',
  array[]::text[], 'authenticated has no privileges on module_migrations');

select ok(
  (select count(*)::int from pg_constraint
    where conrelid = 'meta.module_migrations'::regclass
      and conname = 'ck_module_migrations_checksum') = 1,
  'checksum shape check constraint exists');

-- The constraint accepts null (adopt) and 64 lowercase hex, rejects the rest.
select lives_ok(
  $$insert into meta.module_migrations (module, filename, checksum)
     values ('__tap__', '__tap_null.sql', null)$$,
  'null checksum accepted (pre-checksum adopt path)');
select lives_ok(
  $$insert into meta.module_migrations (module, filename, checksum)
     values ('__tap__', '__tap_hex.sql', repeat('a', 64))$$,
  '64-char hex checksum accepted');

select * from finish();
rollback;
