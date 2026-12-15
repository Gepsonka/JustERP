-- pgTAP: document sharing (issue #92, slice 1).
-- Follows 003_tenancy_test.sql: seeds as the table owner, then runs
-- isolation assertions as erp_engine.
begin;
select plan(13);

select has_table('core', 'doc_share', 'core.doc_share exists');
select has_column('core', 'doc_share', 'entity_key', 'doc_share names its entity');
select has_column('core', 'doc_share', 'document_id', 'doc_share names its document');
select has_column('core', 'doc_share', 'shared_with_user_id', 'doc_share names its recipient');
select has_column('core', 'doc_share', 'can_write', 'doc_share carries write rights');
select has_column('core', 'doc_share', 'can_share', 'doc_share carries share rights');

-- Seed identity accounts first: core."user".id references identity."user"(id).
select identity.provision_user(v.id::uuid, v.email) from (values
  ('aaaaaaaa-0000-0000-0000-000000000001', 'ds1@example.com', 'x'),
  ('bbbbbbbb-0000-0000-0000-000000000002', 'ds2@example.com', 'x')) as v(id, email, encrypted_password);

insert into core.tenant (id, name, slug) values
  ('11111111-1111-1111-1111-111111111111', 'Acme', 'acme'),
  ('22222222-2222-2222-2222-222222222222', 'Globex', 'globex');
insert into core."user" (id, active_tenant_id, display_name) values
  ('aaaaaaaa-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111', 'DS1'),
  ('bbbbbbbb-0000-0000-0000-000000000002', '22222222-2222-2222-2222-222222222222', 'DS2');

-- A user share, an everyone share, and a tenant B share.
insert into core.doc_share
  (id, tenant_id, entity_key, document_id, shared_with_user_id, can_write)
  values
  ('aaaaaaaa-0000-0001-0000-000000000001', '11111111-1111-1111-1111-111111111111',
   't99.Widget', 'aaaaaaaa-0001-0000-0000-000000000001',
   'aaaaaaaa-0000-0000-0000-000000000001', true);
insert into core.doc_share (tenant_id, entity_key, document_id, can_submit)
  values ('11111111-1111-1111-1111-111111111111',
          't99.Widget', 'aaaaaaaa-0001-0000-0000-000000000002', true);
insert into core.doc_share (tenant_id, entity_key, document_id, shared_with_user_id)
  values ('22222222-2222-2222-2222-222222222222',
          't99.Widget', 'bbbbbbbb-0001-0000-0000-000000000009',
          'bbbbbbbb-0000-0000-0000-000000000002');

-- A second share of the same document with the same recipient is rejected.
select throws_ok(
  $$insert into core.doc_share (tenant_id, entity_key, document_id, shared_with_user_id)
    values ('11111111-1111-1111-1111-111111111111',
            't99.Widget', 'aaaaaaaa-0001-0000-0000-000000000001',
            'aaaaaaaa-0000-0000-0000-000000000001')$$,
  '23505'::char(5), null::text, 'duplicate shares are rejected');

-- A share naming another tenant's member is rejected.
select throws_ok(
  $$insert into core.doc_share (tenant_id, entity_key, document_id, shared_with_user_id)
    values ('11111111-1111-1111-1111-111111111111',
            't99.Widget', 'aaaaaaaa-0001-0000-0000-000000000003',
            'bbbbbbbb-0000-0000-0000-000000000002')$$,
  '23514'::char(5), null::text, 'shares cannot name another tenant''s member');

-- Policies and grants.
select policies_are('core', 'doc_share', array['tenant_isolation'],
  'doc_share has the tenant_isolation policy');
select table_privs_are('core', 'doc_share', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine has full DML on doc shares');
select is_empty(
  $$select 1 from information_schema.role_table_grants
    where table_schema = 'core' and table_name = 'doc_share'
      and grantee in ('anon', 'authenticated')$$,
  'anon and authenticated have no grants on doc shares');

-- Isolation as the engine, scoped to tenant A.
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', '11111111-1111-1111-1111-111111111111', true);

select is((select count(*)::int from core.doc_share), 2,
  'tenant A sees only its own shares');
select is(
  (select count(*)::int from core.doc_share
    where shared_with_user_id is null),
  1, 'tenant A sees its everyone share but never tenant B rows');

select * from finish();
rollback;
