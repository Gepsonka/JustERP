-- pgTAP: entity table standards (§6.2–§6.4), outbox shape (§13.1). The audit
-- trail is the engine's kernel write hook (packages/erp-core/tests/test_audit.py).
begin;
select plan(12);

create schema if not exists tst;
select core.create_entity_table('tst', 'doc', false);
select core.create_entity_table('tst', 'doc_item', true);

-- Columns
select has_column('tst', 'doc', 'deleted_at', 'parent table has deleted_at');
select col_not_null('tst', 'doc', 'name', 'parent name is required');
select col_is_null('tst', 'doc_item', 'name', 'child name is optional');
select has_column('tst', 'doc_item', 'parent_id', 'child has parent_id');
select has_column('tst', 'doc_item', 'parent_field', 'child has parent_field');
select has_column('tst', 'doc_item', 'idx', 'child has idx');
select has_column('core', 'company', 'deleted_at', 'core.company upgraded with deleted_at');

-- Grants
select table_privs_are('tst', 'doc', 'erp_engine', array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine has DML');
select ok(not has_table_privilege('public', 'tst.doc',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges');
select ok(not has_table_privilege('public', 'core.company',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on core.company');

-- uuid v7
select is(substr(core.uuid_v7()::text, 15, 1), '7', 'uuid_v7 sets version 7');

-- Outbox
select columns_are('events', 'outbox',
  array['id', 'tenant_id', 'event_type', 'entity_key', 'document_id', 'payload', 'created_at', 'dispatched_at'],
  'outbox matches §13.1');

select * from finish();
rollback;
