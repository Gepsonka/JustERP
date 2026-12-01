-- pgTAP: idempotency keys (issue #104, slice 1).
-- Follows 025_document_sharing_test.sql: seeds as the table owner, then runs
-- isolation assertions as erp_engine.
begin;
select plan(13);

select has_table('core', 'idempotency_key', 'core.idempotency_key exists');
select has_column('core', 'idempotency_key', 'tenant_id', 'keys are tenant-scoped');
select has_column('core', 'idempotency_key', 'user_id', 'keys are user-scoped');
select has_column('core', 'idempotency_key', 'key', 'keys carry the client key');
select has_column('core', 'idempotency_key', 'fingerprint', 'keys carry the request fingerprint');
select has_column('core', 'idempotency_key', 'status_code', 'keys store the replay status');
select has_column('core', 'idempotency_key', 'response_body', 'keys store the replay body');
select has_column('core', 'idempotency_key', 'expires_at', 'keys carry expiry');

-- Seed identity accounts first: core."user".id references identity."user"(id).
select identity.provision_user(v.id::uuid, v.email) from (values
  ('aaaaaaaa-0000-0000-0000-000000000001', 'idem1@example.com', 'x'),
  ('bbbbbbbb-0000-0000-0000-000000000002', 'idem2@example.com', 'x')) as v(id, email, encrypted_password);

insert into core.tenant (id, name, slug) values
  ('11111111-1111-1111-1111-111111111111', 'Acme', 'acme'),
  ('22222222-2222-2222-2222-222222222222', 'Globex', 'globex');
insert into core."user" (id, active_tenant_id, display_name) values
  ('aaaaaaaa-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111', 'IDEM1'),
  ('bbbbbbbb-0000-0000-0000-000000000002', '22222222-2222-2222-2222-222222222222', 'IDEM2');

-- Same key text in two tenants is fine (primary key leads with tenant_id).
insert into core.idempotency_key (tenant_id, user_id, key, fingerprint) values
  ('11111111-1111-1111-1111-111111111111', 'aaaaaaaa-0000-0000-0000-000000000001',
   'op-1', 'fp-1'),
  ('22222222-2222-2222-2222-222222222222', 'bbbbbbbb-0000-0000-0000-000000000002',
   'op-1', 'fp-1');

-- A duplicate key for the same tenant+user is rejected.
select throws_ok(
  $$insert into core.idempotency_key (tenant_id, user_id, key, fingerprint)
    values ('11111111-1111-1111-1111-111111111111', 'aaaaaaaa-0000-0000-0000-000000000001',
            'op-1', 'fp-2')$$,
  '23505'::char(5), null::text, 'duplicate keys are rejected');

-- Policies and grants.
select policies_are('core', 'idempotency_key', array['tenant_isolation'],
  'idempotency_key has the tenant_isolation policy');
select table_privs_are('core', 'idempotency_key', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on idempotency keys');
select is_empty(
  $$select 1 from information_schema.role_table_grants
    where table_schema = 'core' and table_name = 'idempotency_key'
      and grantee in ('anon', 'authenticated')$$,
  'anon and authenticated have no grants on idempotency keys');

-- Isolation as the engine, scoped to tenant A.
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', '11111111-1111-1111-1111-111111111111', true);

select is((select count(*)::int from core.idempotency_key), 1,
  'tenant A sees only its own key');

select * from finish();
rollback;
