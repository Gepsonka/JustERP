-- pgTAP: token claims (ARCHITECTURE.md §15.1, issues #3 and #327).
-- Calls core.token_claims for a user with one tenant, several tenants, a
-- stale active tenant, a platform admin, a service account, and a user
-- without memberships. Also proves that only the sidecar role (erp_auth)
-- can execute it and that erp_auth reads no membership table directly.
begin;
select plan(29);

-- Seed identity accounts first: core."user".id and
-- service_account.auth_user_id reference identity."user"(id).
select identity.provision_user(v.id::uuid, v.email) from (values
  ('11111111-0000-0000-0000-000000000001', 'single@example.com'),
  ('22222222-0000-0000-0000-000000000002', 'multi@example.com'),
  ('33333333-0000-0000-0000-000000000003', 'stale@example.com'),
  ('44444444-0000-0000-0000-000000000004', 'admin@example.com'),
  ('55555555-0000-0000-0000-000000000005', 'svc@example.com'),
  ('66666666-0000-0000-0000-000000000006', 'nomember@example.com'),
  ('77777777-0000-0000-0000-000000000007', 'fallback@example.com')) as v(id, email);

insert into core.tenant (id, name, slug) values
  ('aaaaaaaa-0000-0000-0000-00000000000a', 'Acme', 'acme'),
  ('bbbbbbbb-0000-0000-0000-00000000000b', 'Globex', 'globex');
insert into core."user" (id, active_tenant_id, display_name) values
  ('11111111-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-00000000000a', 'Single'),
  ('22222222-0000-0000-0000-000000000002', 'aaaaaaaa-0000-0000-0000-00000000000a', 'Multi'),
  ('33333333-0000-0000-0000-000000000003', 'bbbbbbbb-0000-0000-0000-00000000000b', 'Stale'),
  ('44444444-0000-0000-0000-000000000004', 'aaaaaaaa-0000-0000-0000-00000000000a', 'Admin'),
  ('66666666-0000-0000-0000-000000000006', null, 'NoMember'),
  ('77777777-0000-0000-0000-000000000007', null, 'Fallback');
insert into core.role (id, tenant_id, name) values
  ('aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', 'aaaaaaaa-0000-0000-0000-00000000000a', 'Tenant Admin'),
  ('aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaabbbb', 'aaaaaaaa-0000-0000-0000-00000000000a', 'Sales User'),
  ('bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb', 'bbbbbbbb-0000-0000-0000-00000000000b', 'Tenant Admin');
insert into core.user_role (tenant_id, user_id, role_id, granted_at) values
  ('aaaaaaaa-0000-0000-0000-00000000000a', '11111111-0000-0000-0000-000000000001', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', '2026-01-01T00:00:00Z'),
  ('aaaaaaaa-0000-0000-0000-00000000000a', '22222222-0000-0000-0000-000000000002', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaabbbb', '2026-01-02T00:00:00Z'),
  ('bbbbbbbb-0000-0000-0000-00000000000b', '22222222-0000-0000-0000-000000000002', 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb', '2026-02-01T00:00:00Z'),
  ('aaaaaaaa-0000-0000-0000-00000000000a', '33333333-0000-0000-0000-000000000003', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaabbbb', '2026-01-03T00:00:00Z'),
  ('aaaaaaaa-0000-0000-0000-00000000000a', '44444444-0000-0000-0000-000000000004', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', '2026-01-04T00:00:00Z'),
  ('aaaaaaaa-0000-0000-0000-00000000000a', '77777777-0000-0000-0000-000000000007', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', '2026-01-01T00:00:00Z'),
  ('bbbbbbbb-0000-0000-0000-00000000000b', '77777777-0000-0000-0000-000000000007', 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb', '2026-03-01T00:00:00Z');
insert into core.platform_admin (user_id) values ('44444444-0000-0000-0000-000000000004');
insert into core.service_account (tenant_id, auth_user_id, owner_user_id, scopes, purpose, enabled) values
  ('bbbbbbbb-0000-0000-0000-00000000000b', '55555555-0000-0000-0000-000000000005',
   '44444444-0000-0000-0000-000000000004', array['invoices:read', 'invoices:write'], 'billing sync', true);

-- Table shape, RLS, grants for the new service_account table.
select has_table('core', 'service_account', 'core.service_account exists');
select columns_are('core', 'service_account',
  array['id', 'tenant_id', 'auth_user_id', 'owner_user_id', 'scopes', 'purpose', 'enabled', 'created_at', 'last_used_at'],
  'service_account has the §15.1 columns');
select policies_are('core', 'service_account', array['tenant_isolation'],
  'service_account is engine-scoped');
select table_privs_are('core', 'service_account', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on service accounts');
select ok(not has_table_privilege('public', 'core.service_account',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no grants on service accounts');

-- Function contract: exists, definer, fixed search_path, stable, executability.
select has_function('core', 'token_claims', array['uuid'], 'token_claims exists');
select is(
  (select p.prosecdef from pg_proc p join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'core' and p.proname = 'token_claims'),
  true, 'token_claims is security definer');
select is(
  (select p.proconfig[1] from pg_proc p join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'core' and p.proname = 'token_claims'),
  'search_path=""', 'token_claims runs with a fixed empty search_path');
select is(
  (select p.provolatile from pg_proc p join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'core' and p.proname = 'token_claims'),
  's', 'token_claims is stable');
select is(
  has_function_privilege('erp_auth', 'core.token_claims(uuid)', 'execute'),
  true, 'erp_auth can execute token_claims');
select is(
  has_function_privilege('erp_engine', 'core.token_claims(uuid)', 'execute'),
  false, 'erp_engine cannot execute token_claims');
select is(
  has_function_privilege('public', 'core.token_claims(uuid)', 'execute'),
  false, 'public cannot execute token_claims');

-- The sidecar role has no direct table access: its membership reads go only
-- through the security definer function.
select is(
  has_table_privilege('erp_auth', 'core.user_role', 'SELECT'),
  false, 'erp_auth has no direct membership access');

-- One tenant: active tenant and its roles are stamped.
select is(
  (select core.token_claims('11111111-0000-0000-0000-000000000001') ->> 'tenant_id'),
  'aaaaaaaa-0000-0000-0000-00000000000a', 'single-tenant user gets their tenant_id');
select is(
  (select core.token_claims('11111111-0000-0000-0000-000000000001') -> 'roles'),
  '["Tenant Admin"]'::jsonb, 'single-tenant user gets their role names');
select is(
  (select core.token_claims('11111111-0000-0000-0000-000000000001') ->> 'principal_type'),
  'user', 'person token carries principal_type user');
select is(
  (select core.token_claims('11111111-0000-0000-0000-000000000001') -> 'platform_admin'),
  'false'::jsonb, 'non-admin token carries platform_admin false');

-- Several tenants: the stored active tenant wins.
select is(
  (select core.token_claims('22222222-0000-0000-0000-000000000002') ->> 'tenant_id'),
  'aaaaaaaa-0000-0000-0000-00000000000a', 'multi-tenant user gets their active tenant');
select is(
  (select core.token_claims('22222222-0000-0000-0000-000000000002') -> 'roles'),
  '["Sales User"]'::jsonb, 'roles are scoped to the active tenant');

-- Stale active tenant (member of A only, active B): falls back to the only tenant.
select is(
  (select core.token_claims('33333333-0000-0000-0000-000000000003') ->> 'tenant_id'),
  'aaaaaaaa-0000-0000-0000-00000000000a', 'stale active tenant falls back to the only membership');

-- No stored tenant, several memberships: falls back to the most recently granted.
select is(
  (select core.token_claims('77777777-0000-0000-0000-000000000007') ->> 'tenant_id'),
  'bbbbbbbb-0000-0000-0000-00000000000b', 'no active tenant falls back to the most recently granted');

-- Platform admin: flag is stamped alongside the tenant claims.
select is(
  (select core.token_claims('44444444-0000-0000-0000-000000000004') -> 'platform_admin'),
  'true'::jsonb, 'platform admin token carries platform_admin true');

-- Service account: tenant plus scopes, principal_type service, no roles.
select is(
  (select core.token_claims('55555555-0000-0000-0000-000000000005') ->> 'tenant_id'),
  'bbbbbbbb-0000-0000-0000-00000000000b', 'service account gets its tenant_id');
select is(
  (select core.token_claims('55555555-0000-0000-0000-000000000005') ->> 'principal_type'),
  'service', 'service account token carries principal_type service');
select is(
  (select core.token_claims('55555555-0000-0000-0000-000000000005') -> 'scopes'),
  '["invoices:read", "invoices:write"]'::jsonb, 'service account gets its scopes');
select ok(
  (select (core.token_claims('55555555-0000-0000-0000-000000000005') -> 'roles') is null),
  'service account carries no roles claim');

-- No memberships: token without tenant_id, empty roles; the API rejects it.
select ok(
  (select not (core.token_claims('66666666-0000-0000-0000-000000000006') ? 'tenant_id')),
  'user without memberships gets no tenant_id');
select is(
  (select core.token_claims('66666666-0000-0000-0000-000000000006') -> 'roles'),
  '[]'::jsonb, 'user without memberships gets empty roles');

-- A null user resolves no claims.
select is(core.token_claims(null), '{}'::jsonb, 'null user id yields empty claims');

select * from finish();
rollback;
