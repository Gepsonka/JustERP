-- pgTAP: core tenancy tables (ARCHITECTURE.md §5, §6.1, §15.1).
-- Follows 002_entity_standards_test.sql: seeds as the table owner, then runs
-- grant assertions as erp_engine.
begin;
select plan(21);

select has_table('core', 'tenant', 'core.tenant exists');
select has_table('core', 'user', 'core.user exists');
select has_table('core', 'role', 'core.role exists');
select has_table('core', 'user_role', 'core.user_role exists');
select has_table('core', 'platform_admin', 'core.platform_admin exists');

-- Seed identity accounts first: core.user.id references identity."user"(id).
select identity.provision_user(v.id::uuid, v.email) from (values
  ('aaaaaaaa-0000-0000-0000-000000000001', 'u1@example.com', 'x'),
  ('bbbbbbbb-0000-0000-0000-000000000002', 'u2@example.com', 'x'),
  ('cccccccc-0000-0000-0000-000000000003', 'u3@example.com', 'x'),
  ('dddddddd-0000-0000-0000-000000000004', 'u4@example.com', 'x'),
  ('eeeeeeee-0000-0000-0000-000000000005', 'u5@example.com', 'x')) as v(id, email, encrypted_password);

-- Two tenants; u1 in A, u2 in B, u3 active in B but also member of A.
insert into core.tenant (id, name, slug) values
  ('11111111-1111-1111-1111-111111111111', 'Acme', 'acme'),
  ('22222222-2222-2222-2222-222222222222', 'Globex', 'globex');
insert into core."user" (id, active_tenant_id, display_name) values
  ('aaaaaaaa-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111', 'U1'),
  ('bbbbbbbb-0000-0000-0000-000000000002', '22222222-2222-2222-2222-222222222222', 'U2'),
  ('cccccccc-0000-0000-0000-000000000003', '22222222-2222-2222-2222-222222222222', 'U3');
insert into core.role (id, tenant_id, name) values
  ('aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', '11111111-1111-1111-1111-111111111111', 'Tenant Admin'),
  ('bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb', '22222222-2222-2222-2222-222222222222', 'Tenant Admin');
insert into core.user_role (tenant_id, user_id, role_id) values
  ('11111111-1111-1111-1111-111111111111', 'aaaaaaaa-0000-0000-0000-000000000001', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'),
  ('11111111-1111-1111-1111-111111111111', 'cccccccc-0000-0000-0000-000000000003', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'),
  ('22222222-2222-2222-2222-222222222222', 'bbbbbbbb-0000-0000-0000-000000000002', 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb');
insert into core.platform_admin (user_id) values ('aaaaaaaa-0000-0000-0000-000000000001');

-- Constraints (owner-level: proves the rules themselves, independent of the engine).
select is(
  (select delete_rule from information_schema.referential_constraints
    where constraint_schema = 'core' and constraint_name = 'fk_user_id'),
  'CASCADE', 'core.user.id cascades from identity.user');
select throws_ok(
  $$insert into core.role (tenant_id, name)
    values ('11111111-1111-1111-1111-111111111111', 'Tenant Admin')$$,
  '23505'::char(5), null::text, 'role names are unique per tenant');
select throws_ok(
  $$insert into core.user_role (tenant_id, user_id, role_id) values
    ('11111111-1111-1111-1111-111111111111',
     'aaaaaaaa-0000-0000-0000-000000000001',
     'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa')$$,
  '23505'::char(5), null::text, 'duplicate membership is rejected');
select throws_ok(
  $$insert into core.user_role (tenant_id, user_id, role_id) values
    ('11111111-1111-1111-1111-111111111111',
     'bbbbbbbb-0000-0000-0000-000000000002',
     'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb')$$,
  '23514'::char(5), null::text, 'membership role must belong to the membership tenant');
select throws_ok(
  $$insert into core."user" (id, active_tenant_id)
    values ('ffffffff-ffff-ffff-ffff-ffffffffffff',
            '11111111-1111-1111-1111-111111111111')$$,
  '23503'::char(5), null::text, 'core.user requires a matching identity.user row');

-- Engine grants: only what the engine needs.
select table_privs_are('core', 'tenant', 'erp_engine',
  array['INSERT', 'SELECT', 'UPDATE'], 'engine can read and manage tenants');
select table_privs_are('core', 'user', 'erp_engine',
  array['INSERT', 'SELECT', 'UPDATE'], 'engine can read and manage users');
select table_privs_are('core', 'role', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on roles');
select table_privs_are('core', 'user_role', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on memberships');
select table_privs_are('core', 'platform_admin', 'erp_engine',
  array['SELECT'], 'engine can only read the admin flag');

-- Client roles have no access to any tenancy table.
select is_empty(
  $$select 1 from information_schema.role_table_grants
    where table_schema = 'core'
      and table_name in ('tenant', 'user', 'role', 'user_role', 'platform_admin')
      and grantee = 'PUBLIC'$$,
  'public have no grants on tenancy tables');

-- Engine DML as the engine role. Tenant scoping is the engine's job (Python
-- isolation suite); the database keeps grants and constraints.
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.user_id', 'aaaaaaaa-0000-0000-0000-000000000001', true);

update core.tenant set name = 'Acme Updated'
  where id = '11111111-1111-1111-1111-111111111111';
select is(
  (select name from core.tenant where id = '11111111-1111-1111-1111-111111111111'),
  'Acme Updated', 'engine can update a tenant row');
select throws_ok(
  $$insert into core.platform_admin (user_id)
    values ('bbbbbbbb-0000-0000-0000-000000000002')$$,
  '42501'::char(5), null::text, 'engine cannot provision platform admins');
update core."user" set display_name = 'U3 in A'
  where id = 'cccccccc-0000-0000-0000-000000000003';
select is(
  (select display_name from core."user" where id = 'cccccccc-0000-0000-0000-000000000003'),
  'U3 in A', 'engine can update member rows');
reset role;

-- Deletes cascade from identity.user through core.user into memberships.
delete from identity."user" where id = 'bbbbbbbb-0000-0000-0000-000000000002';
select is(
  (select count(*)::int from core."user" where id = 'bbbbbbbb-0000-0000-0000-000000000002'),
  0, 'deleting the auth account removes the core.user row');
select is(
  (select count(*)::int from core.user_role where user_id = 'bbbbbbbb-0000-0000-0000-000000000002'),
  0, 'deleting the auth account removes its memberships');

select * from finish();
rollback;
