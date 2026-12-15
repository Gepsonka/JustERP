-- pgTAP: core tenancy tables (ARCHITECTURE.md §5, §6.1, §15.1).
-- Follows 002_entity_standards_test.sql: seeds as the table owner (bypasses
-- RLS), then runs isolation assertions as erp_engine.
begin;
select plan(50);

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

-- Constraints (owner-level: proves the rules themselves, independent of RLS).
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

-- RLS is enabled and forced on all five tables.
select is(
  (select count(*)::int from pg_class c
     join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'core'
      and c.relname in ('tenant', 'user', 'role', 'user_role', 'platform_admin')
      and c.relrowsecurity and c.relforcerowsecurity),
  5, 'RLS is enabled and forced on all tenancy tables');

-- Policies.
-- worker_tenant_list (#30) lets the worker read core.tenant id/status for the
-- @scheduled per-tenant fan-out; it grants no other column and no writes.
-- tenant_member_read (#146) lets list_user_tenants() and
-- GET /api/v1/session/tenants expose exactly the caller's own tenants to
-- erp_engine when only app.user_id is set (no tenant scope).
select policies_are('core', 'tenant', array['tenant_isolation', 'worker_tenant_list', 'tenant_member_read'], 'tenant has its read policies');
select policies_are('core', 'user', array['tenant_membership'], 'user has tenant_membership policy');
select policies_are('core', 'role', array['tenant_isolation'], 'role has tenant_isolation policy');
-- user_role_self_read (#146) lets a user read their own membership rows
-- with only app.user_id set; cross-tenant memberships stay invisible.
select policies_are('core', 'user_role', array['tenant_isolation', 'user_role_self_read'], 'user_role has its read policies');
select policies_are('core', 'platform_admin', array['platform_admin_self_read'], 'platform_admin is self-read only');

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
      and grantee in ('anon', 'authenticated')$$,
  'anon and authenticated have no grants on tenancy tables');

-- Isolation as the engine, scoped to tenant A on behalf of u1.
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', '11111111-1111-1111-1111-111111111111', true);
select set_config('app.user_id', 'aaaaaaaa-0000-0000-0000-000000000001', true);

select is((select count(*)::int from core.tenant), 1, 'tenant A sees only its own tenant row');
select throws_ok(
  $$insert into core.tenant (id, name, slug)
    values ('33333333-3333-3333-3333-333333333333', 'Other', 'other')$$,
  '42501'::char(5), null::text, 'tenant A cannot insert another tenant row');
select is(
  (select array_agg(id order by id)::text from core."user"),
  array['aaaaaaaa-0000-0000-0000-000000000001',
        'cccccccc-0000-0000-0000-000000000003']::text,
  'tenant A sees its members, including multi-tenant u3');
-- Every tenant is seeded with the standard roles (#92), so tenant A sees
-- several roles, all of them its own, including the fixture role.
select is(
  (select count(*)::int from core.role where tenant_id <> '11111111-1111-1111-1111-111111111111'),
  0, 'tenant A sees only its own roles');
select ok(
  exists (select 1 from core.role where id = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'),
  'tenant A sees its fixture role');
select is(
  (select count(*)::int from core.user_role), 2, 'tenant A sees only its own memberships');
-- The same-tenant trigger fires before the RLS check (tenant B's role is
-- invisible from tenant A), so the rejection surfaces as 23503, not 42501.
select throws_ok(
  $$insert into core.user_role (tenant_id, user_id, role_id) values
    ('22222222-2222-2222-2222-222222222222',
     'bbbbbbbb-0000-0000-0000-000000000002',
     'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb')$$,
  '23503'::char(5), null::text, 'tenant A cannot grant memberships in tenant B');
select throws_ok(
  $$insert into core.role (tenant_id, name)
    values ('22222222-2222-2222-2222-222222222222', 'Support')$$,
  '42501'::char(5), null::text, 'tenant A cannot create roles in tenant B');
update core.tenant set name = 'Acme Updated'
  where id = '11111111-1111-1111-1111-111111111111';
select is(
  (select name from core.tenant where id = '11111111-1111-1111-1111-111111111111'),
  'Acme Updated', 'tenant A can update its own tenant row');
select is(
  (select count(*)::int from core.platform_admin), 1,
  'platform admin u1 reads its own admin flag');
select throws_ok(
  $$insert into core.platform_admin (user_id)
    values ('bbbbbbbb-0000-0000-0000-000000000002')$$,
  '42501'::char(5), null::text, 'engine cannot provision platform admins');
update core."user" set display_name = 'U3 in A'
  where id = 'cccccccc-0000-0000-0000-000000000003';
select is(
  (select display_name from core."user" where id = 'cccccccc-0000-0000-0000-000000000003'),
  'U3 in A', 'tenant A can update its member rows');

-- Same engine, now scoped to tenant B on behalf of u2.
select set_config('app.tenant_id', '22222222-2222-2222-2222-222222222222', true);
select set_config('app.user_id', 'bbbbbbbb-0000-0000-0000-000000000002', true);

select is((select count(*)::int from core.tenant), 1, 'tenant B sees only its own tenant row');
select is(
  (select array_agg(id order by id)::text from core."user"),
  array['bbbbbbbb-0000-0000-0000-000000000002',
        'cccccccc-0000-0000-0000-000000000003']::text,
  'tenant B sees u2 and u3 (active tenant B)');
select is(
  (select count(*)::int from core."user" where id = 'aaaaaaaa-0000-0000-0000-000000000001'),
  0, 'tenant B cannot see tenant A-only user u1');
insert into core."user" (id, active_tenant_id, display_name) values
  ('dddddddd-0000-0000-0000-000000000004', '22222222-2222-2222-2222-222222222222', 'U4');
select is(
  (select count(*)::int from core."user" where id = 'dddddddd-0000-0000-0000-000000000004'),
  1, 'tenant B can add a user anchored to itself');
select throws_ok(
  $$insert into core."user" (id, active_tenant_id) values
    ('eeeeeeee-0000-0000-0000-000000000005',
     '11111111-1111-1111-1111-111111111111')$$,
  '42501'::char(5), null::text, 'tenant B cannot add a user anchored to tenant A');
select is(
  (select count(*)::int from core.platform_admin), 0,
  'non-admin u2 sees no platform admin rows');

-- No context at all: clear the user too, because tenant_member_read
-- (#146) deliberately exposes the caller's own tenants to erp_engine
-- whenever app.user_id is set, even without a tenant scope.
select set_config('app.tenant_id', '', true);
select set_config('app.user_id', '', true);
select is((select count(*)::int from core.tenant), 0, 'no tenant context sees no tenants');

-- Membership-scoped self-read (#146): with only app.user_id set, a user
-- sees exactly the tenants they hold a role in, and nothing else.
select set_config('app.user_id', 'aaaaaaaa-0000-0000-0000-000000000001', true);
select is(
  (select count(*)::int from core.tenant), 1,
  'user_id-only context sees exactly the caller''s own tenant');
select is(
  (select slug from core.tenant), 'acme',
  'user_id-only context sees the caller''s tenant slug');
select is(
  (select count(*)::int from core.user_role), 1,
  'user_id-only context sees the caller''s own membership');
select is(
  (select count(*)::int from core.user_role
    where user_id = 'bbbbbbbb-0000-0000-0000-000000000002'), 0,
  'another user''s roles stay invisible without a tenant scope');
select set_config('app.user_id', 'cccccccc-0000-0000-0000-000000000003', true);
select is(
  (select slug from core.tenant), 'acme',
  'visibility follows membership, not the active tenant');
select set_config('app.user_id', '', true);
select is(
  (select count(*)::int from core.tenant), 0,
  'no app.user_id means no tenants are visible');
select is(
  (select count(*)::int from core.user_role), 0,
  'no app.user_id means no memberships are visible');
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
