-- pgTAP: metadata catalog (ARCHITECTURE.md §7.1, §7.5, §8, §9.5, §9.7, issue #7).
-- Tables, RLS, grants, the version counter, and tenant isolation for the
-- tenant-scoped tables. Run with `supabase test db`.
begin;
select plan(40);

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

-- RLS is enabled and forced on all eight metadata tables.
select is(
  (select count(*)::int from pg_class c
     join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'meta'
      and c.relname in ('entity', 'field', 'view', 'patch', 'customization',
                        'installed_module', 'tenant_module', 'metadata_version')
      and c.relrowsecurity and c.relforcerowsecurity),
  8, 'RLS is enabled and forced on all metadata tables');

-- Policies: global catalog is engine-only, tenant tables are tenant-scoped.
select policies_are('meta', 'entity', array['engine_all'], 'entity is engine-only');
select policies_are('meta', 'field', array['engine_all'], 'field is engine-only');
select policies_are('meta', 'view', array['engine_all'], 'view is engine-only');
select policies_are('meta', 'patch', array['engine_all'], 'patch is engine-only');
select policies_are('meta', 'installed_module', array['engine_all'],
  'installed_module is engine-only');
select policies_are('meta', 'metadata_version', array['engine_all'],
  'metadata_version is engine-only');
select policies_are('meta', 'customization', array['tenant_isolation'],
  'customization is tenant-scoped');
select policies_are('meta', 'tenant_module', array['tenant_isolation'],
  'tenant_module is tenant-scoped');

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
      and grantee in ('anon', 'authenticated')$$,
  'anon and authenticated have no grants on metadata tables');

-- Version counter: singleton row, bump returns and persists the new version.
select is((select count(*)::int from meta.metadata_version), 1,
  'metadata_version holds one singleton row');
select ok((select meta.bump_metadata_version())::bigint >= 1,
  'bump_metadata_version returns a positive version');
select set_config('test.bump', (select meta.bump_metadata_version())::text, false);
select is((select version from meta.metadata_version)::text, current_setting('test.bump'),
  'bump_metadata_version persists the new version');

-- Tenant isolation: seed two tenants as the table owner (bypasses RLS).
insert into core.tenant (id, name, slug) values
  ('a1a1a1a1-1111-1111-1111-111111111111', 'Meta A', 'meta-a'),
  ('b2b2b2b2-2222-2222-2222-222222222222', 'Meta B', 'meta-b');
insert into meta.customization (tenant_id, target, kind, payload) values
  ('a1a1a1a1-1111-1111-1111-111111111111', 'core.Company', 'property_override',
   '{"label": "Firm"}'),
  ('b2b2b2b2-2222-2222-2222-222222222222', 'core.Company', 'property_override',
   '{"label": "Societe"}');
insert into meta.tenant_module (tenant_id, module, state) values
  ('a1a1a1a1-1111-1111-1111-111111111111', 'core', 'enabled'),
  ('b2b2b2b2-2222-2222-2222-222222222222', 'core', 'disabled');

grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', 'a1a1a1a1-1111-1111-1111-111111111111', true);

select is((select count(*)::int from meta.customization), 1,
  'tenant A sees only its own customization');
select is((select state from meta.tenant_module), 'enabled',
  'tenant A sees only its own module activation');
select throws_ok(
  $$insert into meta.customization (tenant_id, target, kind, payload) values
    ('b2b2b2b2-2222-2222-2222-222222222222', 'core.Company', 'property_override', '{}')$$,
  '42501'::char(5), null::text, 'tenant A cannot write tenant B customizations');
select throws_ok(
  $$insert into meta.tenant_module (tenant_id, module, state) values
    ('b2b2b2b2-2222-2222-2222-222222222222', 'core', 'enabled')$$,
  '42501'::char(5), null::text, 'tenant A cannot enable modules for tenant B');

-- Global catalog stays readable without any tenant context.
select set_config('app.tenant_id', '', true);
select is((select count(*)::int from meta.customization), 0,
  'no tenant context sees no customizations');

reset role;
select * from finish();
rollback;
