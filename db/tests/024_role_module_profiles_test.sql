-- pgTAP: Role Profiles and Module Profiles (issue #92, slice 1).
-- Follows 003_tenancy_test.sql: seeds as the table owner (bypasses RLS),
-- then runs isolation assertions as erp_engine.
begin;
select plan(29);

select has_table('core', 'role_profile', 'core.role_profile exists');
select has_table('core', 'role_profile_role', 'core.role_profile_role exists');
select has_table('core', 'user_role_profile', 'core.user_role_profile exists');
select has_table('core', 'module_profile', 'core.module_profile exists');
select has_table('core', 'user_module_profile', 'core.user_module_profile exists');
select has_column('core', 'user_role', 'granted_via_profile_id', 'user_role tracks profile provenance');

-- Seed identity accounts first: core.user.id references identity."user"(id).
select identity.provision_user(v.id::uuid, v.email) from (values
  ('aaaaaaaa-0000-0000-0000-000000000001', 'rp1@example.com', 'x'),
  ('bbbbbbbb-0000-0000-0000-000000000002', 'rp2@example.com', 'x'),
  ('cccccccc-0000-0000-0000-000000000003', 'rp3@example.com', 'x')) as v(id, email, encrypted_password);

insert into core.tenant (id, name, slug) values
  ('11111111-1111-1111-1111-111111111111', 'Acme', 'acme'),
  ('22222222-2222-2222-2222-222222222222', 'Globex', 'globex');
insert into core."user" (id, active_tenant_id, display_name) values
  ('aaaaaaaa-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111', 'RP1'),
  ('bbbbbbbb-0000-0000-0000-000000000002', '22222222-2222-2222-2222-222222222222', 'RP2'),
  ('cccccccc-0000-0000-0000-000000000003', '11111111-1111-1111-1111-111111111111', 'RP3');

-- Tenant-scoped roles (Administrator/System Manager arrive via the seed trigger).
insert into core.role (id, tenant_id, name) values
  ('aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', '11111111-1111-1111-1111-111111111111', 'Tenant Admin'),
  ('aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaab', '11111111-1111-1111-1111-111111111111', 'Sales User'),
  ('bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb', '22222222-2222-2222-2222-222222222222', 'Tenant Admin');
insert into core.user_role (tenant_id, user_id, role_id) values
  ('11111111-1111-1111-1111-111111111111', 'aaaaaaaa-0000-0000-0000-000000000001', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'),
  ('22222222-2222-2222-2222-222222222222', 'bbbbbbbb-0000-0000-0000-000000000002', 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb');

-- A role profile bundling Sales User, assigned to u3 (who holds no direct grant).
insert into core.role_profile (id, tenant_id, name) values
  ('aaaaaaaa-0000-0000-0001-000000000001', '11111111-1111-1111-1111-111111111111', 'Warehouse Staff'),
  ('bbbbbbbb-0000-0000-0001-000000000001', '22222222-2222-2222-2222-222222222222', 'B Staff');
insert into core.role_profile_role (tenant_id, profile_id, role_id) values
  ('11111111-1111-1111-1111-111111111111', 'aaaaaaaa-0000-0000-0001-000000000001', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaab');
insert into core.user_role_profile (tenant_id, user_id, profile_id) values
  ('11111111-1111-1111-1111-111111111111', 'cccccccc-0000-0000-0000-000000000003', 'aaaaaaaa-0000-0000-0001-000000000001');

-- A module profile blocking accounting for tenant A; one for B as well.
insert into core.module_profile (id, tenant_id, name, blocked_modules) values
  ('aaaaaaaa-0000-0000-0002-000000000001', '11111111-1111-1111-1111-111111111111', 'No Accounting', array['accounting']),
  ('bbbbbbbb-0000-0000-0002-000000000001', '22222222-2222-2222-2222-222222222222', 'No HR', array['hr']);

-- Policies and grants.
select policies_are('core', 'role_profile', array['tenant_isolation'],
  'role_profile has the tenant_isolation policy');
select policies_are('core', 'role_profile_role', array['tenant_isolation'],
  'role_profile_role has the tenant_isolation policy');
select policies_are('core', 'user_role_profile', array['tenant_isolation'],
  'user_role_profile has the tenant_isolation policy');
select policies_are('core', 'module_profile', array['tenant_isolation'],
  'module_profile has the tenant_isolation policy');
select policies_are('core', 'user_module_profile', array['tenant_isolation'],
  'user_module_profile has the tenant_isolation policy');
select table_privs_are('core', 'role_profile', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on role profiles');
select table_privs_are('core', 'role_profile_role', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on profile bundles');
select table_privs_are('core', 'user_role_profile', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on profile assignments');
select table_privs_are('core', 'module_profile', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on module profiles');
select table_privs_are('core', 'user_module_profile', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on module assignments');
select is_empty(
  $$select 1 from information_schema.role_table_grants
    where table_schema = 'core' and table_name in
      ('role_profile', 'role_profile_role', 'user_role_profile',
       'module_profile', 'user_module_profile')
      and grantee in ('anon', 'authenticated')$$,
  'anon and authenticated have no grants on profile tables');

-- Standard roles are seeded with every tenant.
select results_eq(
  $$select name from core.role
    where tenant_id = '11111111-1111-1111-1111-111111111111' and name in ('Administrator', 'System Manager')
    order by 1$$,
  $$values ('Administrator'), ('System Manager')$$,
  'Administrator and System Manager are seeded per tenant');

-- Sync: the assignment created a profile-derived membership for u3.
select is(
  (select count(*)::int from core.user_role
    where tenant_id = '11111111-1111-1111-1111-111111111111'
      and user_id = 'cccccccc-0000-0000-0000-000000000003'
      and role_id = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaab'
      and granted_via_profile_id = 'aaaaaaaa-0000-0000-0001-000000000001'),
  1, 'assigning a profile grants its roles with provenance');

-- Growing the bundle grants the new role to assigned users.
insert into core.role_profile_role (tenant_id, profile_id, role_id) values
  ('11111111-1111-1111-1111-111111111111', 'aaaaaaaa-0000-0000-0001-000000000001', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa');
select is(
  (select count(*)::int from core.user_role
    where tenant_id = '11111111-1111-1111-1111-111111111111'
      and user_id = 'cccccccc-0000-0000-0000-000000000003'
      and granted_via_profile_id = 'aaaaaaaa-0000-0000-0001-000000000001'),
  2, 'bundle changes propagate to assigned users');

-- A direct grant of the same role survives the bundle shrinking.
insert into core.user_role (tenant_id, user_id, role_id) values
  ('11111111-1111-1111-1111-111111111111', 'cccccccc-0000-0000-0000-000000000003', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaab');
delete from core.role_profile_role
  where profile_id = 'aaaaaaaa-0000-0000-0001-000000000001'
    and role_id = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaab';
select results_eq(
  $$select granted_via_profile_id is null as direct from core.user_role
    where tenant_id = '11111111-1111-1111-1111-111111111111'
      and user_id = 'cccccccc-0000-0000-0000-000000000003'
      and role_id = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaab'$$,
  $$values (true)$$,
  'shrinking the bundle keeps the direct grant, drops the synced one');

-- Unassigning drops the remaining synced rows.
delete from core.user_role_profile
  where user_id = 'cccccccc-0000-0000-0000-000000000003';
select is_empty(
  $$select 1 from core.user_role
    where user_id = 'cccccccc-0000-0000-0000-000000000003'
      and granted_via_profile_id is not null$$,
  'unassigning a profile revokes its synced grants');

-- Cross-tenant bundles and assignments are rejected.
select throws_ok(
  $$insert into core.role_profile_role (tenant_id, profile_id, role_id) values
    ('11111111-1111-1111-1111-111111111111', 'aaaaaaaa-0000-0000-0001-000000000001',
     'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb')$$,
  '23514'::char(5), null::text, 'a bundle cannot include another tenant''s role');
select throws_ok(
  $$insert into core.user_role_profile (tenant_id, user_id, profile_id) values
    ('11111111-1111-1111-1111-111111111111', 'aaaaaaaa-0000-0000-0000-000000000001',
     'bbbbbbbb-0000-0000-0001-000000000001')$$,
  '23514'::char(5), null::text, 'an assignment cannot use another tenant''s profile');

-- Guardrails bind the engine role only (owners bypass, like every other
-- backstop trigger): act as erp_engine from here on, scoped to tenant A.
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', '11111111-1111-1111-1111-111111111111', true);

-- Administrator guardrails: grant it to u1 alone, then try to take it away.
insert into core.user_role (tenant_id, user_id, role_id)
  select '11111111-1111-1111-1111-111111111111', 'aaaaaaaa-0000-0000-0000-000000000001', id
  from core.role where tenant_id = '11111111-1111-1111-1111-111111111111' and name = 'Administrator';
select throws_ok(
  $$delete from core.user_role
    where tenant_id = '11111111-1111-1111-1111-111111111111'
      and user_id = 'aaaaaaaa-0000-0000-0000-000000000001'
      and role_id in (select id from core.role where name = 'Administrator')$$,
  '23514'::char(5), null::text, 'the last Administrator grant cannot be removed');
insert into core.user_role (tenant_id, user_id, role_id)
  select '11111111-1111-1111-1111-111111111111', 'cccccccc-0000-0000-0000-000000000003', id
  from core.role where tenant_id = '11111111-1111-1111-1111-111111111111' and name = 'Administrator';
select lives_ok(
  $$delete from core.user_role
    where tenant_id = '11111111-1111-1111-1111-111111111111'
      and user_id = 'aaaaaaaa-0000-0000-0000-000000000001'
      and role_id in (select id from core.role where name = 'Administrator')$$,
  'removing one of two Administrator grants succeeds');
select throws_ok(
  $$delete from core.role
    where tenant_id = '11111111-1111-1111-1111-111111111111' and name = 'Administrator'$$,
  '23514'::char(5), null::text, 'the Administrator role itself cannot be removed');

-- Isolation: still the engine, still scoped to tenant A.

select is((select count(*)::int from core.role_profile), 1,
  'tenant A sees only its own role profiles');
select is((select blocked_modules from core.module_profile where name = 'No Accounting'),
  array['accounting'],
  'tenant A cannot see tenant B''s blocked modules');

select * from finish();
rollback;
