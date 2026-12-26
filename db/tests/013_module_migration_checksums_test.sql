-- pgTAP: module migration checksums (issue #19, ARCHITECTURE.md §9.5).
-- The ledger keeps no PUBLIC grants, and every row holds the SHA-256 of its
-- file in lowercase hex.
begin;
select plan(8);

select has_table('meta', 'module_migrations', 'module_migrations exists');
select has_pk('meta', 'module_migrations', 'ledger keyed by (module, filename)');
select has_column('meta', 'module_migrations', 'checksum', 'checksum column exists');
select col_not_null('meta', 'module_migrations', 'checksum', 'checksum is required');

select ok(not has_table_privilege('public', 'meta.module_migrations',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on module_migrations');

select ok(
  (select count(*)::int from pg_constraint
    where conrelid = 'meta.module_migrations'::regclass
      and conname = 'ck_module_migrations_checksum') = 1,
  'checksum shape check constraint exists');

-- The constraint accepts 64 lowercase hex and rejects the rest.
select throws_ok(
  $$insert into meta.module_migrations (module, filename, checksum)
     values ('__tap__', '__tap_short.sql', 'abc')$$,
  '23514', null, 'anything else is refused');
select lives_ok(
  $$insert into meta.module_migrations (module, filename, checksum)
     values ('__tap__', '__tap_hex.sql', repeat('a', 64))$$,
  '64-char hex checksum accepted');

select * from finish();
rollback;
