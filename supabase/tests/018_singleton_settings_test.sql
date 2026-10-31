-- pgTAP: singleton settings helper (issue #37, migration 0023).
begin;
select plan(6);

create schema if not exists tst;
select core.create_entity_table('tst', 'singleton_doc', false);
select core.make_singleton('tst', 'singleton_doc');

-- Helper state
select has_column('meta', 'entity', 'is_singleton', 'meta.entity records the singleton flag');
select has_index('tst', 'singleton_doc', 'ux_singleton_doc_singleton_tenant',
  'make_singleton adds the (tenant_id) unique index');

-- Enforcement: one row per tenant, conflict on the second
select lives_ok(
  $$insert into tst.singleton_doc (tenant_id, name) values ('00000000-0000-0000-0000-000000000101', 'S1')$$,
  'first singleton row inserts');
select throws_ok(
  $$insert into tst.singleton_doc (tenant_id, name) values ('00000000-0000-0000-0000-000000000101', 'S2')$$,
  '23505'::char(5), null::text, 'second row for the same tenant violates the singleton index');
select lives_ok(
  $$insert into tst.singleton_doc (tenant_id, name) values ('00000000-0000-0000-0000-000000000102', 'S1')$$,
  'another tenant inserts its own singleton row');
select is_empty(
  $$insert into tst.singleton_doc (tenant_id, name) values ('00000000-0000-0000-0000-000000000101', 'S3')
    on conflict (tenant_id) do nothing returning id$$,
  'ON CONFLICT DO NOTHING keeps concurrent first reads idempotent');

select * from finish();
rollback;
