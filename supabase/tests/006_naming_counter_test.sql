-- pgTAP: naming counter table (issue #10).
-- Forced RLS, tenant isolation, engine-only grants. Run with `supabase test db`.
begin;
select plan(11);

select has_table('core', 'naming_counter', 'core.naming_counter exists');
select columns_are('core', 'naming_counter',
  array['tenant_id', 'series_key', 'last_value'],
  'naming_counter has exactly the expected columns');
select is(
  (select string_agg(a.attname, ',' order by array_position(c.conkey, a.attnum))
     from pg_constraint c
     join pg_attribute a on a.attrelid = c.conrelid and a.attnum = any (c.conkey)
    where c.conrelid = 'core.naming_counter'::regclass and c.contype = 'p'),
  'tenant_id,series_key',
  'naming_counter primary key is (tenant_id, series_key)');

-- RLS is enabled and forced.
select is(
  (select (c.relrowsecurity and c.relforcerowsecurity)::int
     from pg_class c join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'core' and c.relname = 'naming_counter'),
  1, 'RLS is enabled and forced on naming_counter');

select policies_are('core', 'naming_counter', array['tenant_isolation'],
  'naming_counter is tenant-scoped');

-- Engine grants: full DML; nobody else gets anything.
select table_privs_are('core', 'naming_counter', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'],
  'engine has full DML on naming_counter');
select is_empty(
  $$select grantee from information_schema.role_table_grants
     where table_schema = 'core' and table_name = 'naming_counter'
       and grantee in ('public', 'anon', 'authenticated')$$,
  'no grants on naming_counter for public/anon/authenticated');

-- Series keys are per-tenant: the same key may exist for two tenants.
select col_not_null('core', 'naming_counter', 'tenant_id', 'tenant_id is required');
select col_not_null('core', 'naming_counter', 'series_key', 'series_key is required');
select col_not_null('core', 'naming_counter', 'last_value', 'last_value is required');
select ok(
  (select count(*) > 0
     from pg_constraint
    where conrelid = 'core.naming_counter'::regclass
      and contype = 'c'
      and conname = 'naming_counter_last_value_check'),
  'last_value is positive');

select * from finish();
rollback;
