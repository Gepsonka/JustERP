-- pgTAP: idempotency keys (issue #104, slice 1).
-- Follows 025_document_sharing_test.sql: seeds and runs the
-- isolation assertions as the table owner.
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

-- An answer without its content is one that was forgotten, with its fingerprint.
select lives_ok(
  $$update core.idempotency_key set status_code = 201, records = '{crm.Customer:1}',
      fingerprint = null where tenant_id = '11111111-1111-1111-1111-111111111111'$$,
  'a forgotten answer has neither content nor fingerprint');
select throws_ok(
  $$update core.idempotency_key set fingerprint = 'fp-1'
    where tenant_id = '11111111-1111-1111-1111-111111111111'$$,
  '23514'::char(5), null::text, 'a forgotten answer keeps no fingerprint');
select throws_ok(
  $$update core.idempotency_key set status_code = 201, response_body = '{}'
    where tenant_id = '22222222-2222-2222-2222-222222222222'$$,
  '23514'::char(5), null::text, 'an answer says which records it holds');

-- Grants.
select is_empty(
  $$select 1 from information_schema.role_table_grants
    where table_schema = 'core' and table_name = 'idempotency_key'
      and grantee = 'PUBLIC'$$,
  'public have no grants on idempotency keys');

select * from finish();
rollback;
