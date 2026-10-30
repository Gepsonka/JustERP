-- pgTAP: tenant sample-data seed tracking (issue #20).
-- Table, RLS, grants, and tenant isolation. Run with `supabase test db`.
begin;
select plan(9);

select has_table('meta', 'tenant_sample_seed', 'meta.tenant_sample_seed exists');
select has_column('meta', 'tenant_sample_seed', 'tenant_id', 'seed has tenant_id');
select has_column('meta', 'tenant_sample_seed', 'loaded_at', 'seed has loaded_at');
select has_column(
  'meta', 'tenant_sample_seed', 'loaded_modules', 'seed has loaded_modules'
);

select policies_are(
  'meta', 'tenant_sample_seed', array['tenant_isolation'],
  'seed is tenant-scoped'
);

select table_privs_are(
  'meta', 'tenant_sample_seed', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on seed'
);

select is_empty(
  $$select 1 from information_schema.role_table_grants
    where table_schema = 'meta'
      and table_name = 'tenant_sample_seed'
      and grantee in ('anon', 'authenticated')$$,
  'anon and authenticated have no grants on seed');

-- Tenant isolation: seed two tenants as the table owner (bypasses RLS).
insert into core.tenant (id, name, slug) values
  ('c3c3c3c3-3333-3333-3333-333333333333', 'Seed A', 'seed-a'),
  ('d4d4d4d4-4444-4444-4444-444444444444', 'Seed B', 'seed-b');
insert into meta.tenant_sample_seed (tenant_id, loaded_modules) values
  ('c3c3c3c3-3333-3333-3333-333333333333', '{core,crm}');

grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', 'c3c3c3c3-3333-3333-3333-333333333333', true);

select is(
  (select count(*)::int from meta.tenant_sample_seed), 1,
  'tenant A sees only its own seed row'
);
select throws_ok(
  $$insert into meta.tenant_sample_seed (tenant_id) values
    ('d4d4d4d4-4444-4444-4444-444444444444')$$,
  '42501'::char(5), null::text, 'tenant A cannot seed tenant B');

select * from finish();
rollback;
