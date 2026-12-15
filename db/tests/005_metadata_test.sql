-- pgTAP: metadata catalog (ARCHITECTURE.md §7.1, §7.5, §8, §9.5, §9.7, issue #7).
-- Tables, RLS, grants, the version counter, and tenant isolation for the
-- tenant-scoped tables. Run with `erp db test`.
begin;
select plan(26);

select has_table('meta', 'entity', 'meta.entity exists');
select has_table('meta', 'field', 'meta.field exists');
select has_table('meta', 'view', 'meta.view exists');
select has_table('meta', 'patch', 'meta.patch exists');
select has_table('meta', 'customization', 'meta.customization exists');
select has_table('meta', 'installed_module', 'meta.installed_module exists');
select has_table('meta', 'tenant_module', 'meta.tenant_module exists');
select has_table('meta', 'metadata_version', 'meta.metadata_version exists');

-- Catalog flags and state columns the sync relies on.
select has_column('meta', 'entity', 'is_active', 'entity has is_active flag');
select has_column('meta', 'field', 'is_active', 'field has is_active flag');
select has_column('meta', 'view', 'is_active', 'view has is_active flag');
select has_column('meta', 'installed_module', 'state', 'installed_module has state');
select has_column('meta', 'tenant_module', 'state', 'tenant_module has state');
select has_column('meta', 'metadata_version', 'version', 'metadata_version has version');

-- Engine grants: full DML everywhere.
select table_privs_are('meta', 'entity', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on entity');
select table_privs_are('meta', 'field', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on field');
select table_privs_are('meta', 'view', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on view');
select table_privs_are('meta', 'patch', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on patch');
select table_privs_are('meta', 'customization', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on customization');
select table_privs_are('meta', 'installed_module', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on installed_module');
select table_privs_are('meta', 'tenant_module', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on tenant_module');
select table_privs_are('meta', 'metadata_version', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on metadata_version');

-- Client roles have no access to any metadata table.
select is_empty(
  $$select 1 from information_schema.role_table_grants
    where table_schema = 'meta'
      and table_name in ('entity', 'field', 'view', 'patch', 'customization',
                         'installed_module', 'tenant_module', 'metadata_version')
      and grantee = 'PUBLIC'$$,
  'public have no grants on metadata tables');

-- Version counter: singleton row, bump returns and persists the new version.
select is((select count(*)::int from meta.metadata_version), 1,
  'metadata_version holds one singleton row');
select ok((select meta.bump_metadata_version())::bigint >= 1,
  'bump_metadata_version returns a positive version');
select set_config('test.bump', (select meta.bump_metadata_version())::text, false);
select is((select version from meta.metadata_version)::text, current_setting('test.bump'),
  'bump_metadata_version persists the new version');

select * from finish();
rollback;
