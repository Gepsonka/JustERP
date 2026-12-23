-- pgTAP: user management and invitations (issue #215).
-- Seeds and runs the guardrail and isolation assertions as the table owner,
-- following 024_role_module_profiles_test.sql.
begin;
select plan(15);

select has_table('core', 'tenant_member', 'core.tenant_member exists');
select has_table('core', 'invitation', 'core.invitation exists');
select has_column('core', 'tenant_member', 'is_active', 'tenant_member tracks the active flag');
select has_column('core', 'tenant_member', 'user_type', 'tenant_member tracks the user type');
select has_column('core', 'tenant_member', 'default_company_id', 'tenant_member tracks the default company');
select has_column('core', 'invitation', 'status', 'invitation tracks its lifecycle status');

-- Two tenants with their standard roles (the engine seeds them with every
-- tenant through a kernel write hook, issue #360; owner SQL seeds them here).
insert into core.tenant (id, name, slug) values
  ('11111111-1111-1111-1111-111111111111', 'Acme', 'acme'),
  ('22222222-2222-2222-2222-222222222222', 'Globex', 'globex');
insert into core.role (tenant_id, name)
  select t.id, r.name
  from core.tenant t
  cross join (values ('Administrator'), ('System Manager')) as r(name)
  where t.id in ('11111111-1111-1111-1111-111111111111', '22222222-2222-2222-2222-222222222222');
insert into core."user" (id, active_tenant_id, display_name) values
  ('aaaaaaaa-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111', 'UM1'),
  ('bbbbbbbb-0000-0000-0000-000000000002', '11111111-1111-1111-1111-111111111111', 'UM2'),
  ('cccccccc-0000-0000-0000-000000000003', '22222222-2222-2222-2222-222222222222', 'UM3');
-- UM1: owner of A (Tenant Admin + Administrator); UM2: member of A; UM3: owner of B.
-- Fresh tenants only seed Administrator/System Manager: tenant creation adds
-- the legacy Tenant Admin role the same way `erp tenant create` does.
insert into core.role (id, tenant_id, name) values
  ('aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaac', '11111111-1111-1111-1111-111111111111', 'Tenant Admin');
insert into core.user_role (tenant_id, user_id, role_id)
  select '11111111-1111-1111-1111-111111111111', 'aaaaaaaa-0000-0000-0000-000000000001', id
  from core.role where tenant_id = '11111111-1111-1111-1111-111111111111' and name in ('Tenant Admin', 'Administrator');
insert into core.user_role (tenant_id, user_id, role_id)
  select '11111111-1111-1111-1111-111111111111', 'bbbbbbbb-0000-0000-0000-000000000002', id
  from core.role where tenant_id = '11111111-1111-1111-1111-111111111111' and name = 'System Manager';
insert into core.user_role (tenant_id, user_id, role_id)
  select '22222222-2222-2222-2222-222222222222', 'cccccccc-0000-0000-0000-000000000003', id
  from core.role where tenant_id = '22222222-2222-2222-2222-222222222222' and name = 'Administrator';

-- Membership rows (the engine creates them with the first grant, issue #360).
insert into core.tenant_member (tenant_id, user_id) values
  ('11111111-1111-1111-1111-111111111111', 'aaaaaaaa-0000-0000-0000-000000000001'),
  ('11111111-1111-1111-1111-111111111111', 'bbbbbbbb-0000-0000-0000-000000000002'),
  ('22222222-2222-2222-2222-222222222222', 'cccccccc-0000-0000-0000-000000000003');
select is(
  (select count(*)::int from core.tenant_member
    where tenant_id = '11111111-1111-1111-1111-111111111111'),
  2, 'membership rows exist for every member of A');

-- Grants.
select is_empty(
  $$select 1 from information_schema.role_table_grants
    where table_schema = 'core' and table_name in ('tenant_member', 'invitation')
      and grantee = 'PUBLIC'$$,
  'public have no grants on membership tables');

-- The identity-reading helpers moved to the engine (issue #362): identity
-- lives in its own database, read through the sign-in service.
select hasnt_function('core', 'list_tenant_users', array['uuid'],
  'list_tenant_users is gone (erp_core.kernel.directory)');
select hasnt_function('core', 'check_invitation_acceptance', array['uuid', 'uuid', 'text'],
  'check_invitation_acceptance is gone (erp_core.kernel.invitations)');

-- Invitations: one pending row per (tenant, email); the same address may be
-- invited to the second tenant independently.
insert into core.invitation (tenant_id, email, role_ids, expires_at)
  select '11111111-1111-1111-1111-111111111111', 'invited@example.com',
    array[id], now() + interval '1 day'
  from core.role
  where tenant_id = '11111111-1111-1111-1111-111111111111' and name = 'System Manager';
select throws_ok(
  $$insert into core.invitation (tenant_id, email) values
    ('11111111-1111-1111-1111-111111111111', 'invited@example.com')$$,
  '23505'::char(5), null::text, 'a second pending invitation for the same address fails');
select lives_ok(
  $$insert into core.invitation (tenant_id, email) values
    ('22222222-2222-2222-2222-222222222222', 'invited@example.com')$$,
  'the same address can be invited to the second tenant');

-- The acceptance checks (wrong email, unknown, revoked, expired, accepted,
-- unconfirmed pre-existing account) are Python now (issue #362,
-- packages/erp-core/tests).

-- The administrator guardrails are kernel write hooks now (issue #360,
-- tests in packages/erp-core/tests/test_access_guards.py); owner SQL is not
-- guarded.

-- A second administrator; deactivation and reactivation leave audit rows.
insert into core.user_role (tenant_id, user_id, role_id)
  select '11111111-1111-1111-1111-111111111111', 'bbbbbbbb-0000-0000-0000-000000000002', id
  from core.role where tenant_id = '11111111-1111-1111-1111-111111111111' and name in ('Tenant Admin', 'Administrator');
select lives_ok(
  $$update core.tenant_member set is_active = false, deactivated_at = now()
    where tenant_id = '11111111-1111-1111-1111-111111111111'
      and user_id = 'aaaaaaaa-0000-0000-0000-000000000001'$$,
  'the engine can deactivate a membership');
select lives_ok(
  $$update core.tenant_member set is_active = true, deactivated_at = null
    where tenant_id = '11111111-1111-1111-1111-111111111111'
      and user_id = 'aaaaaaaa-0000-0000-0000-000000000001'$$,
  'reactivation restores the membership');
select lives_ok(
  $$delete from core.user_role
    where tenant_id = '11111111-1111-1111-1111-111111111111'
      and user_id = 'bbbbbbbb-0000-0000-0000-000000000002'
      and role_id in (select id from core.role where name = 'Tenant Admin')$$,
  'the engine can remove a grant');

-- Every lifecycle change is audited (§19) by the engine's audit hook
-- (packages/erp-core/tests/test_audit.py).

select * from finish();
rollback;
