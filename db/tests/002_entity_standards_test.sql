-- pgTAP: entity table standards (§6.2–§6.4), audit trigger (§19), outbox shape (§13.1).
begin;
select plan(19);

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

-- Policies and grants
select policies_are('tst', 'doc', array['tenant_isolation'], 'parent has tenant_isolation policy');
select policies_are('core', 'company', array['tenant_isolation'], 'core.company has tenant_isolation policy');
select table_privs_are('tst', 'doc', 'erp_engine', array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine has DML');
select ok(not has_table_privilege('public', 'tst.doc',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges');
select ok(not has_table_privilege('public', 'core.company',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on core.company');

-- uuid v7
select is(substr(core.uuid_v7()::text, 15, 1), '7', 'uuid_v7 sets version 7');

-- RLS as the engine role
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', '00000000-0000-0000-0000-00000000000a', true);
select set_config('app.user_id', '00000000-0000-0000-0000-0000000000a1', true);
insert into tst.doc (tenant_id, name) values ('00000000-0000-0000-0000-00000000000a', 'A-1');
select throws_ok(
  $$insert into tst.doc (tenant_id, name) values ('00000000-0000-0000-0000-00000000000b', 'B-1')$$,
  '42501'::char(5), null::text, 'engine cannot write another tenant''s row');
select is((select count(*) from tst.doc)::int, 1, 'engine sees own tenant row');
update tst.doc set custom = '{"tier": "gold"}' where name = 'A-1';

select is(
  (select array_agg(action order by created_at, action) from audit.change_log where entity = 'tst.doc'),
  array['insert', 'update'], 'audit trigger logs insert and update');
select is(
  (select diff -> 'custom' -> 'new' ->> 'tier' from audit.change_log where entity = 'tst.doc' and action = 'update'),
  'gold', 'update diff records the new value');

select set_config('app.tenant_id', '', true);
select is((select count(*) from tst.doc)::int, 0, 'no tenant context sees no rows');
reset role;

-- Outbox
select columns_are('events', 'outbox',
  array['id', 'tenant_id', 'event_type', 'entity_key', 'document_id', 'payload', 'created_at', 'dispatched_at'],
  'outbox matches §13.1');

select * from finish();
rollback;
