-- pgTAP: tenant sample-data seed tracking (issue #20).
-- Table and grants. Run with `erp db test`.
begin;
select plan(6);

select has_table('meta', 'tenant_sample_seed', 'meta.tenant_sample_seed exists');
select has_column('meta', 'tenant_sample_seed', 'tenant_id', 'seed has tenant_id');
select has_column('meta', 'tenant_sample_seed', 'loaded_at', 'seed has loaded_at');
select has_column(
  'meta', 'tenant_sample_seed', 'loaded_modules', 'seed has loaded_modules'
);


select table_privs_are(
  'meta', 'tenant_sample_seed', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on seed'
);

select is_empty(
  $$select 1 from information_schema.role_table_grants
    where table_schema = 'meta'
      and table_name = 'tenant_sample_seed'
      and grantee = 'PUBLIC'$$,
  'public have no grants on seed');

select * from finish();
rollback;
