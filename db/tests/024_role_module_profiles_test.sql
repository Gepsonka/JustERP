-- pgTAP: Role Profiles and Module Profiles (issue #92, slice 1).
-- Follows 003_tenancy_test.sql: seeds as the table owner,
-- then runs isolation assertions as erp_engine.
begin;
select plan(15);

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

-- Tenant-scoped roles.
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

-- Grants.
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
      and grantee = 'PUBLIC'$$,
  'public have no grants on profile tables');

-- Standard-role seeding, profile sync, cross-tenant bundles and
-- assignments, and the Administrator guardrails are kernel write hooks
-- (issue #360): packages/erp-core/tests/test_access_guards.py.

-- A profile grant is a user_role row with provenance; a direct grant of the
-- same role coexists with it (the partial unique indexes scope each kind).
insert into core.user_role (tenant_id, user_id, role_id, granted_via_profile_id) values
  ('11111111-1111-1111-1111-111111111111', 'cccccccc-0000-0000-0000-000000000003',
   'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaab', 'aaaaaaaa-0000-0000-0001-000000000001');
select lives_ok(
  $$insert into core.user_role (tenant_id, user_id, role_id) values
    ('11111111-1111-1111-1111-111111111111', 'cccccccc-0000-0000-0000-000000000003',
     'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaab')$$,
  'a direct grant coexists with a profile grant of the same role');
select throws_ok(
  $$insert into core.user_role (tenant_id, user_id, role_id, granted_via_profile_id) values
    ('11111111-1111-1111-1111-111111111111', 'cccccccc-0000-0000-0000-000000000003',
     'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaab', 'aaaaaaaa-0000-0000-0001-000000000001')$$,
  '23505'::char(5), null::text, 'one profile grants a role once');
select throws_ok(
  $$insert into core.user_role (tenant_id, user_id, role_id, granted_via_profile_id) values
    ('11111111-1111-1111-1111-111111111111', 'cccccccc-0000-0000-0000-000000000003',
     'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaab', 'bbbbbbbb-0000-0000-0001-000000000001')$$,
  '23503'::char(5), null::text, 'a grant cannot name another tenant''s profile');

select * from finish();
rollback;
