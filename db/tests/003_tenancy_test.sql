-- pgTAP: core tenancy tables (ARCHITECTURE.md §5, §6.1, §15.1).
-- Follows 002_entity_standards_test.sql: seeds and asserts as the table owner.
begin;
select plan(14);

select has_table('core', 'tenant', 'core.tenant exists');
select has_table('core', 'user', 'core.user exists');
select has_table('core', 'role', 'core.role exists');
select has_table('core', 'user_role', 'core.user_role exists');
select has_table('core', 'platform_admin', 'core.platform_admin exists');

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
-- Identity lives in its own database (issue #362): no identity schema here,
-- and core.user.id is checked by a kernel write hook, not a foreign key.
select hasnt_schema('identity', 'the main database has no identity schema');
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
-- A membership role of the same tenant is a kernel write hook (issue #360,
-- packages/erp-core/tests/test_access_guards.py).
select is_empty(
  $$select 1 from pg_constraint
    where conrelid = 'core."user"'::regclass and contype = 'f'
      and confrelid <> 'core.tenant'::regclass$$,
  'core.user has no foreign key besides its active tenant');

-- Client roles have no access to any tenancy table.
select is_empty(
  $$select 1 from information_schema.role_table_grants
    where table_schema = 'core'
      and table_name in ('tenant', 'user', 'role', 'user_role', 'platform_admin')
      and grantee = 'PUBLIC'$$,
  'public have no grants on tenancy tables');

-- Engine DML. Tenant scoping is the engine's job (Python isolation suite);
-- the database keeps grants and constraints.
select set_config('app.user_id', 'aaaaaaaa-0000-0000-0000-000000000001', true);

update core.tenant set name = 'Acme Updated'
  where id = '11111111-1111-1111-1111-111111111111';
select is(
  (select name from core.tenant where id = '11111111-1111-1111-1111-111111111111'),
  'Acme Updated', 'engine can update a tenant row');
update core."user" set display_name = 'U3 in A'
  where id = 'cccccccc-0000-0000-0000-000000000003';
select is(
  (select display_name from core."user" where id = 'cccccccc-0000-0000-0000-000000000003'),
  'U3 in A', 'engine can update member rows');

-- Deleting a core.user row cascades into its memberships (the engine deletes
-- the kernel row when it deletes the identity user).
delete from core."user" where id = 'bbbbbbbb-0000-0000-0000-000000000002';
select is(
  (select count(*)::int from core."user" where id = 'bbbbbbbb-0000-0000-0000-000000000002'),
  0, 'the core.user row is gone');
select is(
  (select count(*)::int from core.user_role where user_id = 'bbbbbbbb-0000-0000-0000-000000000002'),
  0, 'deleting the core.user row removes its memberships');

select * from finish();
rollback;
