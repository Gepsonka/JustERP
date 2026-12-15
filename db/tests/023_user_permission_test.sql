-- pgTAP: core.user_permission (User Permissions, issue #92 slice 1).
-- Follows 003_tenancy_test.sql: seeds as the table owner (bypasses RLS),
-- then runs isolation assertions as erp_engine.
begin;
select plan(15);

select has_table('core', 'user_permission', 'core.user_permission exists');
select has_column('core', 'user_permission', 'tenant_id', 'has tenant_id');
select has_column('core', 'user_permission', 'user_id', 'has user_id');
select has_column('core', 'user_permission', 'entity_key', 'has entity_key');
select has_column('core', 'user_permission', 'value', 'has value');
select has_column('core', 'user_permission', 'apply_to_all', 'has apply_to_all');
select has_column('core', 'user_permission', 'entities', 'has entities');
select has_column('core', 'user_permission', 'is_default', 'has is_default');

-- Seed identity accounts first: core.user.id references identity."user"(id).
select identity.provision_user(v.id::uuid, v.email) from (values
  ('aaaaaaaa-0000-0000-0000-000000000001', 'up1@example.com', 'x'),
  ('bbbbbbbb-0000-0000-0000-000000000002', 'up2@example.com', 'x')) as v(id, email, encrypted_password);

insert into core.tenant (id, name, slug) values
  ('11111111-1111-1111-1111-111111111111', 'Acme', 'acme'),
  ('22222222-2222-2222-2222-222222222222', 'Globex', 'globex');
insert into core."user" (id, active_tenant_id, display_name) values
  ('aaaaaaaa-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111', 'UP1'),
  ('bbbbbbbb-0000-0000-0000-000000000002', '22222222-2222-2222-2222-222222222222', 'UP2');

-- One restriction per tenant: u1 sees Company A, u2 sees Company B.
insert into core.user_permission (tenant_id, user_id, entity_key, value, is_default) values
  ('11111111-1111-1111-1111-111111111111', 'aaaaaaaa-0000-0000-0000-000000000001',
   't99.Company', 'aaaaaaaa-0000-0000-0000-0000000000a1', true),
  ('22222222-2222-2222-2222-222222222222', 'bbbbbbbb-0000-0000-0000-000000000002',
   't99.Company', 'bbbbbbbb-0000-0000-0000-0000000000b2', false);

-- A scoped restriction (apply_to_all = false) names its queried entities.
insert into core.user_permission
  (tenant_id, user_id, entity_key, value, apply_to_all, entities) values
  ('11111111-1111-1111-1111-111111111111', 'aaaaaaaa-0000-0000-0000-000000000001',
   't99.Territory', 'aaaaaaaa-0000-0000-0000-0000000000a2', false, array['t99.Invoice']);

select throws_ok(
  $$insert into core.user_permission (tenant_id, user_id, entity_key, value) values
    ('11111111-1111-1111-1111-111111111111', 'aaaaaaaa-0000-0000-0000-000000000001',
     't99.Company', 'aaaaaaaa-0000-0000-0000-0000000000a1')$$,
  '23505'::char(5), null::text, 'duplicate user/entity/value is rejected');
select throws_ok(
  $$insert into core.user_permission
    (tenant_id, user_id, entity_key, value, apply_to_all, entities) values
    ('11111111-1111-1111-1111-111111111111', 'aaaaaaaa-0000-0000-0000-000000000001',
     't99.Company', 'aaaaaaaa-0000-0000-0000-0000000000a9', false, '{}')$$,
  '23514'::char(5), null::text, 'scoped restriction needs at least one entity');

-- Policies and grants.
select policies_are('core', 'user_permission', array['tenant_isolation'],
  'user_permission has the tenant_isolation policy');
select table_privs_are('core', 'user_permission', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on user permissions');
select is_empty(
  $$select 1 from information_schema.role_table_grants
    where table_schema = 'core' and table_name = 'user_permission'
      and grantee in ('anon', 'authenticated')$$,
  'anon and authenticated have no grants on user permissions');

-- Isolation as the engine, scoped to tenant A.
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', '11111111-1111-1111-1111-111111111111', true);

select is((select count(*)::int from core.user_permission), 2,
  'tenant A sees only its own user permissions');
select is((select value::text from core.user_permission where entity_key = 't99.Company'),
  'aaaaaaaa-0000-0000-0000-0000000000a1',
  'tenant A cannot see tenant B restricted values');

select * from finish();
rollback;
