-- pgTAP: tenant and company brand assets (issue #109).
--
-- Covers migration 0060/0063 (core.tenant_asset with bytea storage,
-- redacted audit) and 0062 (tenant_member_self_read): table and
-- columns, forced RLS with the tenant isolation policy, engine-only
-- grants, unique scope indexes, the audit trigger (metadata only, never
-- the bytes), cross-tenant read/write refusal, the self-read policy
-- shape (SELECT only, own rows), and my_default_company (own live
-- company, null when soft-deleted or foreign).
begin;
select plan(34);

select has_table('core', 'tenant_asset', 'core.tenant_asset exists');
select has_pk('core', 'tenant_asset', 'brand assets have a primary key');
select is(
  (select conname from pg_constraint
    where conrelid = 'core.tenant_asset'::regclass and contype = 'p'),
  'pk_tenant_asset', 'the primary key is named pk_tenant_asset');
select has_column('core', 'tenant_asset', 'tenant_id', 'assets are tenant-scoped');
select has_column('core', 'tenant_asset', 'company_id', 'assets scope to a company or null');
select has_column('core', 'tenant_asset', 'kind', 'assets name their kind');
select has_column('core', 'tenant_asset', 'media_type', 'assets record the sniffed type');
select has_column('core', 'tenant_asset', 'data', 'assets store the bytes');
select has_column('core', 'tenant_asset', 'byte_size', 'assets store the size');
select has_column('core', 'tenant_asset', 'sha256', 'assets store the content hash');
select is(
  (select count(*)::int from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'core' and c.relname = 'tenant_asset'
      and c.relrowsecurity and c.relforcerowsecurity),
  1, 'RLS is enabled and forced on core.tenant_asset');
select policies_are('core', 'tenant_asset', array['tenant_isolation'],
  'tenant assets isolate by tenant');
select table_privs_are('core', 'tenant_asset', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine manages brand assets');
select is_empty(
  $$select 1 from information_schema.role_table_grants
    where table_schema = 'core' and table_name = 'tenant_asset'
      and grantee in ('anon', 'authenticated')$$,
  'anon and authenticated have no grants on brand assets');
select has_index('core', 'tenant_asset', 'uq_tenant_asset_tenant_kind',
  'tenant-level assets are unique per kind');
select has_index('core', 'tenant_asset', 'uq_tenant_asset_company_kind',
  'company assets are unique per company and kind');
select has_trigger('core', 'tenant_asset', 'audit_change',
  'brand asset writes are audited');
select policies_are('core', 'tenant_member',
  array['tenant_isolation', 'tenant_member_self_read'],
  'memberships isolate by tenant, self reads by user');
select is(
  (select count(*)::int from pg_policies
    where schemaname = 'core' and tablename = 'tenant_member'
      and policyname = 'tenant_member_self_read' and cmd = 'SELECT'),
  1, 'the membership self-read policy is SELECT-only');
select has_function('core', 'my_default_company', array['uuid', 'uuid'],
  'the default-company lookup exists');
select function_privs_are('core', 'my_default_company', array['uuid', 'uuid'], 'erp_engine',
  array['EXECUTE'], 'the engine resolves default companies');
select is_empty(
  $$select 1 from information_schema.role_routine_grants
    where routine_schema = 'core' and routine_name = 'my_default_company'
      and grantee in ('anon', 'authenticated')$$,
  'anon and authenticated cannot resolve default companies');

-- Scratch tenants, users and a company (rolled back with the test).
select identity.provision_user(v.id::uuid, v.email) from (values
  ('aaaaaaaa-0000-4000-8000-000000000046', 't46a@example.com', 'x'),
  ('bbbbbbbb-0000-4000-8000-000000000046', 't46b@example.com', 'x')) as v(id, email, encrypted_password);
insert into core.tenant (id, name, slug) values
  ('a0000000-0000-4000-8000-000000000046', 'T46 A', 't46a'),
  ('b0000000-0000-4000-8000-000000000046', 'T46 B', 't46b');
insert into core."user" (id, active_tenant_id) values
  ('aaaaaaaa-0000-4000-8000-000000000046', 'a0000000-0000-4000-8000-000000000046'),
  ('bbbbbbbb-0000-4000-8000-000000000046', 'a0000000-0000-4000-8000-000000000046');
insert into core.tenant_member (tenant_id, user_id) values
  ('a0000000-0000-4000-8000-000000000046', 'aaaaaaaa-0000-4000-8000-000000000046'),
  ('a0000000-0000-4000-8000-000000000046', 'bbbbbbbb-0000-4000-8000-000000000046');
insert into core.role (id, tenant_id, name) values
  ('c0000000-0000-4000-8000-000000000046', 'a0000000-0000-4000-8000-000000000046', 'Tenant Admin');
insert into core.user_role (tenant_id, user_id, role_id) values
  ('a0000000-0000-4000-8000-000000000046', 'aaaaaaaa-0000-4000-8000-000000000046',
   'c0000000-0000-4000-8000-000000000046');
insert into core.company (id, tenant_id, name, company_name) values
  ('d0000000-0000-4000-8000-000000000046', 'a0000000-0000-4000-8000-000000000046',
   't46co', 'T46 Co');
update core.tenant_member
  set default_company_id = 'd0000000-0000-4000-8000-000000000046'
  where tenant_id = 'a0000000-0000-4000-8000-000000000046'
    and user_id = 'aaaaaaaa-0000-4000-8000-000000000046';

-- Guardrail behaviour, as erp_engine scoped to tenant A / user A.
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', 'a0000000-0000-4000-8000-000000000046', true);
select set_config('app.user_id', 'aaaaaaaa-0000-4000-8000-000000000046', true);

select lives_ok(
  $$insert into core.tenant_asset (tenant_id, kind, media_type, data, byte_size, sha256)
    values ('a0000000-0000-4000-8000-000000000046', 'logo', 'image/png', '\x89504e47'::bytea, 4,
            '0019dfc4b7f26e36c3a57836d28516b1849d1a84c54d7d2053ea8f2d0526a7fe')$$,
  'the engine stores a tenant logo');
select ok(
  not (select diff ? 'data' from audit.change_log
    where tenant_id = 'a0000000-0000-4000-8000-000000000046'
      and entity = 'core.tenant_asset' order by created_at desc limit 1),
  'the audit row redacts the image bytes');
select ok(
  (select diff ?& array['media_type', 'byte_size', 'sha256'] from audit.change_log
    where tenant_id = 'a0000000-0000-4000-8000-000000000046'
      and entity = 'core.tenant_asset' order by created_at desc limit 1),
  'the audit row keeps media type, size and hash');
select ok(
  (select length(diff::text) < 4096 from audit.change_log
    where tenant_id = 'a0000000-0000-4000-8000-000000000046'
      and entity = 'core.tenant_asset' order by created_at desc limit 1),
  'the redacted audit row stays small');
select is(
  (select count(*)::int from core.tenant_asset
    where tenant_id = 'b0000000-0000-4000-8000-000000000046'),
  0, 'tenant B sees none of tenant A brand files');
select throws_ok(
  $$insert into core.tenant_asset (tenant_id, kind, media_type, data, byte_size, sha256)
    values ('b0000000-0000-4000-8000-000000000046', 'logo', 'image/png', '\x89504e47'::bytea, 4,
            '0019dfc4b7f26e36c3a57836d28516b1849d1a84c54d7d2053ea8f2d0526a7fe')$$,
  '42501', null, 'writing into another tenant is refused');
select set_config('app.tenant_id', '', true);
select is(
  (select count(*)::int from core.tenant_member),
  1, 'outside any tenant a caller sees only their own membership row');
select set_config('app.user_id', 'bbbbbbbb-0000-4000-8000-000000000046', true);
select is(
  (select count(*)::int from core.tenant_member),
  1, 'each caller sees exactly their own row');
select is(
  (select count(*)::int from core.tenant_member
    where user_id = 'aaaaaaaa-0000-4000-8000-000000000046'),
  0, 'another user''s membership row stays invisible');
select set_config('app.tenant_id', 'a0000000-0000-4000-8000-000000000046', true);
select set_config('app.user_id', 'aaaaaaaa-0000-4000-8000-000000000046', true);
select is(
  core.my_default_company(
    'a0000000-0000-4000-8000-000000000046', 'aaaaaaaa-0000-4000-8000-000000000046'),
  'd0000000-0000-4000-8000-000000000046'::uuid, 'the lookup returns the own live company');
update core.company set deleted_at = now()
  where id = 'd0000000-0000-4000-8000-000000000046';
select is(
  core.my_default_company(
    'a0000000-0000-4000-8000-000000000046', 'aaaaaaaa-0000-4000-8000-000000000046'),
  null::uuid, 'a soft-deleted company reads back as no company');
select is(
  core.my_default_company(
    'b0000000-0000-4000-8000-000000000046', 'aaaaaaaa-0000-4000-8000-000000000046'),
  null::uuid, 'another tenant resolves to no company');

select * from finish();
rollback;
