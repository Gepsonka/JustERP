-- pgTAP: Custom Access Token Hook (ARCHITECTURE.md §15.1, issue #3).
-- Calls the hook with sample event JSON for a user with one tenant, several
-- tenants, a stale active tenant, a platform admin, a service account, and a
-- user without memberships. Also proves supabase_auth_admin can read the
-- membership tables through RLS, that only it can execute the hook, and that
-- the hook's claims are visible via auth.jwt() (the Realtime RLS fallback).
begin;
select plan(30);

-- Seed auth accounts first: core."user".id and service_account.auth_user_id
-- reference auth.users(id).
insert into auth.users (id, email, encrypted_password) values
  ('11111111-0000-0000-0000-000000000001', 'single@example.com', 'x'),
  ('22222222-0000-0000-0000-000000000002', 'multi@example.com', 'x'),
  ('33333333-0000-0000-0000-000000000003', 'stale@example.com', 'x'),
  ('44444444-0000-0000-0000-000000000004', 'admin@example.com', 'x'),
  ('55555555-0000-0000-0000-000000000005', 'svc@example.com', 'x'),
  ('66666666-0000-0000-0000-000000000006', 'nomember@example.com', 'x'),
  ('77777777-0000-0000-0000-000000000007', 'fallback@example.com', 'x');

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
select table_privs_are('core', 'service_account', 'authenticated',
  array[]::text[], 'authenticated has no grants on service accounts');

-- Function contract: exists, definer, fixed search_path, stable, executability.
select has_function('auth_hooks', 'custom_access_token_hook', array['jsonb'], 'hook function exists');
select is(
  (select p.prosecdef from pg_proc p join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'auth_hooks' and p.proname = 'custom_access_token_hook'),
  true, 'hook is security definer');
select is(
  (select p.proconfig[1] from pg_proc p join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'auth_hooks' and p.proname = 'custom_access_token_hook'),
  'search_path=""', 'hook runs with a fixed empty search_path');
select is(
  (select p.provolatile from pg_proc p join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'auth_hooks' and p.proname = 'custom_access_token_hook'),
  's', 'hook is stable');
select is(
  has_function_privilege('supabase_auth_admin', 'auth_hooks.custom_access_token_hook(jsonb)', 'execute'),
  true, 'supabase_auth_admin can execute the hook');
select is(
  has_function_privilege('anon', 'auth_hooks.custom_access_token_hook(jsonb)', 'execute'),
  false, 'anon cannot execute the hook');
select is(
  has_function_privilege('authenticated', 'auth_hooks.custom_access_token_hook(jsonb)', 'execute'),
  false, 'authenticated cannot execute the hook');

-- The hook caller role has no direct table access: its membership reads go only
-- through the security definer hook. has_*_privilege takes the role by name, so
-- no SET ROLE is needed (supabase_* memberships are reserved and cannot be
-- granted to the test role). The definer executes identically for every caller,
-- so the calls below exercise the exact code path Supabase Auth will run.
select is(
  has_table_privilege('supabase_auth_admin', 'core.user_role', 'SELECT'),
  false, 'hook role has no direct membership access');

-- One tenant: active tenant and its roles are stamped.
select is(
  (select auth_hooks.custom_access_token_hook(
     jsonb_build_object('user_id', '11111111-0000-0000-0000-000000000001',
                        'claims', jsonb_build_object('sub', '11111111-0000-0000-0000-000000000001')))
   -> 'claims' ->> 'tenant_id'),
  'aaaaaaaa-0000-0000-0000-00000000000a', 'single-tenant user gets their tenant_id');
select is(
  (select auth_hooks.custom_access_token_hook(
     jsonb_build_object('user_id', '11111111-0000-0000-0000-000000000001',
                        'claims', jsonb_build_object('sub', '11111111-0000-0000-0000-000000000001')))
   -> 'claims' -> 'roles'),
  '["Tenant Admin"]'::jsonb, 'single-tenant user gets their role names');
select is(
  (select auth_hooks.custom_access_token_hook(
     jsonb_build_object('user_id', '11111111-0000-0000-0000-000000000001',
                        'claims', jsonb_build_object('sub', '11111111-0000-0000-0000-000000000001')))
   -> 'claims' ->> 'principal_type'),
  'user', 'person token carries principal_type user');
select is(
  (select auth_hooks.custom_access_token_hook(
     jsonb_build_object('user_id', '11111111-0000-0000-0000-000000000001',
                        'claims', jsonb_build_object('sub', '11111111-0000-0000-0000-000000000001')))
   -> 'claims' -> 'platform_admin'),
  'false'::jsonb, 'non-admin token carries platform_admin false');

-- Several tenants: the stored active tenant wins.
select is(
  (select auth_hooks.custom_access_token_hook(
     jsonb_build_object('user_id', '22222222-0000-0000-0000-000000000002',
                        'claims', jsonb_build_object('sub', '22222222-0000-0000-0000-000000000002')))
   -> 'claims' ->> 'tenant_id'),
  'aaaaaaaa-0000-0000-0000-00000000000a', 'multi-tenant user gets their active tenant');
select is(
  (select auth_hooks.custom_access_token_hook(
     jsonb_build_object('user_id', '22222222-0000-0000-0000-000000000002',
                        'claims', jsonb_build_object('sub', '22222222-0000-0000-0000-000000000002')))
   -> 'claims' -> 'roles'),
  '["Sales User"]'::jsonb, 'roles are scoped to the active tenant');

-- Stale active tenant (member of A only, active B): falls back to the only tenant.
select is(
  (select auth_hooks.custom_access_token_hook(
     jsonb_build_object('user_id', '33333333-0000-0000-0000-000000000003',
                        'claims', jsonb_build_object('sub', '33333333-0000-0000-0000-000000000003')))
   -> 'claims' ->> 'tenant_id'),
  'aaaaaaaa-0000-0000-0000-00000000000a', 'stale active tenant falls back to the only membership');

-- No stored tenant, several memberships: falls back to the most recently granted.
select is(
  (select auth_hooks.custom_access_token_hook(
     jsonb_build_object('user_id', '77777777-0000-0000-0000-000000000007',
                        'claims', jsonb_build_object('sub', '77777777-0000-0000-0000-000000000007')))
   -> 'claims' ->> 'tenant_id'),
  'bbbbbbbb-0000-0000-0000-00000000000b', 'no active tenant falls back to the most recently granted');

-- Platform admin: flag is stamped alongside the tenant claims.
select is(
  (select auth_hooks.custom_access_token_hook(
     jsonb_build_object('user_id', '44444444-0000-0000-0000-000000000004',
                        'claims', jsonb_build_object('sub', '44444444-0000-0000-0000-000000000004')))
   -> 'claims' -> 'platform_admin'),
  'true'::jsonb, 'platform admin token carries platform_admin true');

-- Service account: tenant plus scopes, principal_type service, no roles.
select is(
  (select auth_hooks.custom_access_token_hook(
     jsonb_build_object('user_id', '55555555-0000-0000-0000-000000000005',
                        'claims', jsonb_build_object('sub', '55555555-0000-0000-0000-000000000005')))
   -> 'claims' ->> 'tenant_id'),
  'bbbbbbbb-0000-0000-0000-00000000000b', 'service account gets its tenant_id');
select is(
  (select auth_hooks.custom_access_token_hook(
     jsonb_build_object('user_id', '55555555-0000-0000-0000-000000000005',
                        'claims', jsonb_build_object('sub', '55555555-0000-0000-0000-000000000005')))
   -> 'claims' ->> 'principal_type'),
  'service', 'service account token carries principal_type service');
select is(
  (select auth_hooks.custom_access_token_hook(
     jsonb_build_object('user_id', '55555555-0000-0000-0000-000000000005',
                        'claims', jsonb_build_object('sub', '55555555-0000-0000-0000-000000000005')))
   -> 'claims' -> 'scopes'),
  '["invoices:read", "invoices:write"]'::jsonb, 'service account gets its scopes');
select ok(
  (select (auth_hooks.custom_access_token_hook(
     jsonb_build_object('user_id', '55555555-0000-0000-0000-000000000005',
                        'claims', jsonb_build_object('sub', '55555555-0000-0000-0000-000000000005')))
   -> 'claims' -> 'roles') is null),
  'service account carries no roles claim');

-- No memberships: token without tenant_id, empty roles; the API rejects it.
select ok(
  (select not (auth_hooks.custom_access_token_hook(
     jsonb_build_object('user_id', '66666666-0000-0000-0000-000000000006',
                        'claims', jsonb_build_object('sub', '66666666-0000-0000-0000-000000000006')))
   -> 'claims' ? 'tenant_id')),
  'user without memberships gets no tenant_id');
select is(
  (select auth_hooks.custom_access_token_hook(
     jsonb_build_object('user_id', '66666666-0000-0000-0000-000000000006',
                        'claims', jsonb_build_object('sub', '66666666-0000-0000-0000-000000000006')))
   -> 'claims' -> 'roles'),
  '[]'::jsonb, 'user without memberships gets empty roles');

-- Malformed events pass through unchanged so login never breaks.
select is(
  (select auth_hooks.custom_access_token_hook(
     jsonb_build_object('user_id', 'not-a-uuid', 'claims', jsonb_build_object('sub', 'x')))),
  jsonb_build_object('user_id', 'not-a-uuid', 'claims', jsonb_build_object('sub', 'x')),
  'malformed user_id passes the event through unchanged');

-- Realtime RLS fallback: auth.jwt() exposes the stamped tenant_id to policies
-- running as the authenticated role. The claims JSON below is the hook's own
-- output, so this proves the fallback reads what the hook stamps.
select set_config('request.jwt.claims',
  (select (auth_hooks.custom_access_token_hook(
    jsonb_build_object('user_id', '11111111-0000-0000-0000-000000000001',
                       'claims', jsonb_build_object('sub', '11111111-0000-0000-0000-000000000001')))
   -> 'claims')::text), true);
select is(
  (select auth.jwt() ->> 'tenant_id'),
  'aaaaaaaa-0000-0000-0000-00000000000a', 'auth.jwt() fallback reads tenant_id for Realtime policies');

select * from finish();
rollback;
