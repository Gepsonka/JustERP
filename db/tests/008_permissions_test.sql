-- pgTAP: permission catalog (ARCHITECTURE.md §15.2–§15.4, issue #26).
-- Tables, RLS, grants. Run with `erp db test`.
begin;
select plan(27);

select has_table('meta', 'permission', 'meta.permission exists');
select has_table('meta', 'record_rule', 'meta.record_rule exists');

select has_column('meta', 'permission', 'entity_key', 'permission has entity_key');
select has_column('meta', 'permission', 'role', 'permission has role');
select has_column('meta', 'permission', 'permlevel', 'permission has permlevel');
select has_column('meta', 'permission', 'module', 'permission has module');
select has_column('meta', 'permission', 'can_read', 'permission has can_read');
select has_column('meta', 'permission', 'can_write', 'permission has can_write');
select has_column('meta', 'permission', 'can_create', 'permission has can_create');
select has_column('meta', 'permission', 'can_delete', 'permission has can_delete');
select has_column('meta', 'permission', 'can_submit', 'permission has can_submit');
select has_column('meta', 'permission', 'can_cancel', 'permission has can_cancel');
select has_column('meta', 'permission', 'can_export', 'permission has can_export');
select has_column('meta', 'permission', 'can_print', 'permission has can_print');
select has_column('meta', 'permission', 'if_owner', 'permission has if_owner');
select has_column('meta', 'permission', 'is_active', 'permission has is_active flag');

select has_column('meta', 'record_rule', 'entity_key', 'record_rule has entity_key');
select has_column('meta', 'record_rule', 'roles', 'record_rule has roles');
select has_column('meta', 'record_rule', 'apply_to', 'record_rule has apply_to');
select has_column('meta', 'record_rule', 'filter', 'record_rule has filter');

-- RLS is enabled and forced on both permission tables.
select is(
  (select count(*)::int from pg_class c
     join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'meta'
      and c.relname in ('permission', 'record_rule')
      and c.relrowsecurity and c.relforcerowsecurity),
  2, 'RLS is enabled and forced on both permission tables');

-- Policies: engine-only, like the rest of the global catalog.
select policies_are('meta', 'permission', array['engine_all'], 'permission is engine-only');
select policies_are('meta', 'record_rule', array['engine_all'], 'record_rule is engine-only');

-- Engine grants: full DML; client roles get nothing.
select table_privs_are('meta', 'permission', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on permission');
select table_privs_are('meta', 'record_rule', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on record_rule');
select ok(not has_table_privilege('public', 'meta.permission',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no grants on permission');
select ok(not has_table_privilege('public', 'meta.record_rule',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no grants on record_rule');

select * from finish();
rollback;
