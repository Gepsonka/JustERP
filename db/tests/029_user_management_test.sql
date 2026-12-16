-- pgTAP: user management and invitations (issue #215).
-- Seeds as the table owner, then runs guardrail and
-- isolation assertions as erp_engine, following 024_role_module_profiles_test.sql.
begin;
select plan(43);

select has_table('core', 'tenant_member', 'core.tenant_member exists');
select has_table('core', 'invitation', 'core.invitation exists');
select has_column('core', 'tenant_member', 'is_active', 'tenant_member tracks the active flag');
select has_column('core', 'tenant_member', 'user_type', 'tenant_member tracks the user type');
select has_column('core', 'tenant_member', 'default_company_id', 'tenant_member tracks the default company');
select has_column('core', 'invitation', 'status', 'invitation tracks its lifecycle status');

-- Seed identity accounts first: core.user.id references identity."user"(id).
select identity.provision_user(v.id::uuid, v.email) from (values
  ('aaaaaaaa-0000-0000-0000-000000000001', 'um1@example.com', 'x'),
  ('bbbbbbbb-0000-0000-0000-000000000002', 'um2@example.com', 'x'),
  ('cccccccc-0000-0000-0000-000000000003', 'um3@example.com', 'x'),
  ('dddddddd-0000-0000-0000-000000000004', 'invited@example.com', 'x')) as v(id, email, encrypted_password);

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
select table_privs_are('core', 'tenant_member', 'erp_engine',
  array['INSERT', 'SELECT', 'UPDATE'], 'engine can read and flip membership state');
select table_privs_are('core', 'invitation', 'erp_engine',
  array['INSERT', 'SELECT', 'UPDATE'], 'engine can run the invitation lifecycle');
select is_empty(
  $$select 1 from information_schema.role_table_grants
    where table_schema = 'core' and table_name in ('tenant_member', 'invitation')
      and grantee = 'PUBLIC'$$,
  'public have no grants on membership tables');

-- Helpers exist with the engine grant.
select has_function('core', 'find_auth_user_id_by_email', array['text'],
  'find_auth_user_id_by_email exists');
select has_function('core', 'list_tenant_users', array['uuid'],
  'list_tenant_users exists');
select has_function('core', 'list_user_sessions', array['uuid'],
  'list_user_sessions exists');
select has_function('core', 'revoke_user_sessions', array['uuid'],
  'revoke_user_sessions exists');
select has_function('core', 'check_invitation_acceptance', array['uuid', 'uuid', 'text'],
  'check_invitation_acceptance exists');
select has_function('core', 'my_pending_invitations', array['text'],
  'my_pending_invitations exists');

-- Sessions for UM1 (owner seed): listed, then revoked, through the helpers.
insert into identity.session (id, user_id, user_agent, ip_address, token, expires_at, updated_at) values
  ('aaaaaaaa-aaaa-0001-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001', 'pgTAP', '127.0.0.1',
   'tap-token-1', now() + interval '1 day', now()),
  ('aaaaaaaa-aaaa-0001-0000-000000000002', 'aaaaaaaa-0000-0000-0000-000000000001', 'pgTAP', '127.0.0.1',
   'tap-token-2', now() - interval '1 day', now());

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

-- Wrong-email accept proves nothing about other tenants: insufficient privilege, not found.
select throws_ok(
  $$select core.check_invitation_acceptance(
    (select id from core.invitation
      where tenant_id = '11111111-1111-1111-1111-111111111111' and status = 'pending'),
    'dddddddd-0000-0000-0000-000000000004', 'someone-else@example.com')$$,
  '42501'::char(5), null::text, 'accepting with the wrong email is forbidden');
select throws_ok(
  $$select core.check_invitation_acceptance('99999999-9999-9999-9999-999999999999',
    'dddddddd-0000-0000-0000-000000000004', 'invited@example.com')$$,
  'P0002'::char(5), null::text, 'accepting an unknown invitation id is not found');

-- Revoked and expired invitations cannot be accepted.
update core.invitation set status = 'revoked', revoked_at = now()
  where tenant_id = '22222222-2222-2222-2222-222222222222' and email = 'invited@example.com';
select throws_ok(
  $$select core.check_invitation_acceptance(
    (select id from core.invitation
      where tenant_id = '22222222-2222-2222-2222-222222222222' and email = 'invited@example.com'),
    'dddddddd-0000-0000-0000-000000000004', 'invited@example.com')$$,
  '23514'::char(5), null::text, 'a revoked invitation cannot be accepted');
update core.invitation set status = 'pending', revoked_at = null, expires_at = now() - interval '1 hour'
  where tenant_id = '22222222-2222-2222-2222-222222222222' and email = 'invited@example.com';
select throws_ok(
  $$select core.check_invitation_acceptance(
    (select id from core.invitation
      where tenant_id = '22222222-2222-2222-2222-222222222222' and email = 'invited@example.com'),
    'dddddddd-0000-0000-0000-000000000004', 'invited@example.com')$$,
  '23514'::char(5), null::text, 'an expired invitation cannot be accepted');
update core.invitation set status = 'expired', expires_at = now() + interval '1 day'
  where tenant_id = '22222222-2222-2222-2222-222222222222' and email = 'invited@example.com';
select throws_ok(
  $$select core.check_invitation_acceptance(
    (select id from core.invitation
      where tenant_id = '22222222-2222-2222-2222-222222222222' and email = 'invited@example.com'),
    'dddddddd-0000-0000-0000-000000000004', 'invited@example.com')$$,
  '23514'::char(5), null::text, 'a stored-expired invitation cannot be accepted');

-- The administrator guardrails are kernel write hooks now (issue #360,
-- tests in packages/erp-core/tests/test_access_guards.py); owner SQL is not
-- guarded. Act as erp_engine from here on.
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;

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

-- Directory and lookup helpers.
select is(
  (select count(*)::int from core.list_tenant_users('11111111-1111-1111-1111-111111111111')),
  2, 'tenant A lists exactly its own members');
select is(
  (select email from core.list_tenant_users('11111111-1111-1111-1111-111111111111') where user_id = 'aaaaaaaa-0000-0000-0000-000000000001'),
  'um1@example.com', 'the directory exposes the auth email');
select is(
  (select roles from core.list_tenant_users('11111111-1111-1111-1111-111111111111') where user_id = 'aaaaaaaa-0000-0000-0000-000000000001'),
  array['Administrator', 'Tenant Admin'], 'the directory aggregates every effective role');
select is(
  (select core.find_auth_user_id_by_email('UM2@EXAMPLE.COM')),
  'bbbbbbbb-0000-0000-0000-000000000002'::uuid, 'auth lookup is case-insensitive');
select is(
  (select core.find_auth_user_id_by_email('nobody@example.com')),
  null::uuid, 'auth lookup returns null for unknown addresses');
select is(
  (select count(*)::int from core.my_pending_invitations('invited@example.com')),
  1, 'the invitee sees their pending invitation for A');
select is(
  (select count(*)::int from core.my_pending_invitations('um1@example.com')),
  0, 'other addresses see no invitations');

-- Sessions: listed with device facts, then revoked through the helper.
select is(
  (select count(*)::int from core.list_user_sessions('aaaaaaaa-0000-0000-0000-000000000001')),
  1, 'the helper lists the user''s active sessions');
select is(
  (select core.revoke_user_sessions('aaaaaaaa-0000-0000-0000-000000000001')),
  2, 'revocation removes the live and the expired session');
select is(
  (select count(*)::int from core.list_user_sessions('aaaaaaaa-0000-0000-0000-000000000001')),
  0, 'no sessions remain after revocation');

-- The acceptance checks pass for the invited address and return the tenant;
-- the API then writes the membership through the engine (issue #360).
select is(
  (select core.check_invitation_acceptance(
    (select id from core.invitation
      where tenant_id = '11111111-1111-1111-1111-111111111111'
        and email = 'invited@example.com' and status = 'pending'),
    'dddddddd-0000-0000-0000-000000000004', 'invited@example.com')),
  '11111111-1111-1111-1111-111111111111'::uuid, 'the checks return the invitation''s tenant');
insert into core."user" (id, active_tenant_id)
  values ('dddddddd-0000-0000-0000-000000000004', '11111111-1111-1111-1111-111111111111');
update core.invitation
  set status = 'accepted', accepted_at = now(), auth_user_id = 'dddddddd-0000-0000-0000-000000000004'
  where tenant_id = '11111111-1111-1111-1111-111111111111' and email = 'invited@example.com';
select lives_ok(
  $$select core.check_invitation_acceptance(
    (select id from core.invitation
      where tenant_id = '11111111-1111-1111-1111-111111111111' and email = 'invited@example.com'),
    'dddddddd-0000-0000-0000-000000000004', 'invited@example.com')$$,
  'checking an invitation the caller accepted is a harmless replay');
select throws_ok(
  $$select core.check_invitation_acceptance(
    (select id from core.invitation
      where tenant_id = '11111111-1111-1111-1111-111111111111' and email = 'invited@example.com'),
    'cccccccc-0000-0000-0000-000000000003', 'invited@example.com')$$,
  '23514'::char(5), null::text, 'an invitation accepted by someone else stays accepted');

-- A pre-existing account accepts only with a confirmed email (issue #215
-- follow-up): UM2's address already had an identity user when invited.
-- Owner writes need the owner role back briefly (auth.* is owner-only).
reset role;
insert into core.invitation (tenant_id, email, role_ids, preexisting_auth_user)
  select '11111111-1111-1111-1111-111111111111', 'um2@example.com',
    array[id], true
  from core.role
  where tenant_id = '11111111-1111-1111-1111-111111111111' and name = 'System Manager';
set local role erp_engine;
select throws_ok(
  $$select core.check_invitation_acceptance(
    (select id from core.invitation
      where tenant_id = '11111111-1111-1111-1111-111111111111'
        and email = 'um2@example.com' and status = 'pending'),
    'bbbbbbbb-0000-0000-0000-000000000002', 'um2@example.com')$$,
  '42501'::char(5), null::text, 'an unconfirmed pre-existing account cannot accept');
reset role;
update identity."user" set email_verified = true
  where id = 'bbbbbbbb-0000-0000-0000-000000000002';
set local role erp_engine;
select lives_ok(
  $$select core.check_invitation_acceptance(
    (select id from core.invitation
      where tenant_id = '11111111-1111-1111-1111-111111111111'
        and email = 'um2@example.com' and status = 'pending'),
    'bbbbbbbb-0000-0000-0000-000000000002', 'um2@example.com')$$,
  'confirming the address unblocks acceptance');

-- Every lifecycle change is audited (§19).
select ok(
  exists (select 1 from audit.change_log
    where tenant_id = '11111111-1111-1111-1111-111111111111'
      and entity = 'core.tenant_member'),
  'deactivation and reactivation leave membership audit rows');
select ok(
  exists (select 1 from audit.change_log
    where tenant_id = '11111111-1111-1111-1111-111111111111'
      and entity = 'core.invitation'),
  'invitations leave audit rows');

select * from finish();
rollback;
