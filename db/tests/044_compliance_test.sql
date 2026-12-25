-- pgTAP: the personal_data flag (issues #71, #358; the audit scrub guard is a
-- kernel write hook since #357, packages/erp-core/tests/test_audit.py).
--
-- `meta.field.personal_data` flags GDPR personal data (§19): the metadata
-- sync carries it from `personal_data: true` in entity YAML. The
-- anonymization exception to submitted/cancelled immutability (personal
-- columns and custom keys only, with the transaction-local
-- `app.anonymize_entity` setting) belongs to the kernel's lifecycle write
-- hooks in Python (`erp_core.kernel.document_guards`, tested in
-- `packages/erp-core/tests/test_document_guards.py`). Client roles hold no
-- grants on business tables, so the setting is unreachable through them.
-- Run with `erp db test`.
begin;
select plan(3);

-- Catalog: the flag the lifecycle hooks, the sync and the compiler read.
select has_column('meta', 'field', 'personal_data',
  'meta.field has personal_data');

create schema t44;
select core.create_entity_table('t44', 'doc', false);
alter table t44.doc add column email text;
insert into meta.entity (key, module, table_name, label, is_child, definition)
  values ('t44.Doc', 't44', 't44.doc', 'Doc', false, '{}');
insert into meta.field
  (entity_key, fieldname, module, fieldtype, label, storage, personal_data)
  values
    ('t44.Doc', 'email', 't44', 'data', 'Email', 'column', true),
    ('t44.Doc', 'status', 't44', 'data', 'Status', 'column', false);
select is(
  (select count(*)::int from meta.field
    where entity_key = 't44.Doc' and personal_data and is_active), 1,
  'one t44.Doc field is flagged personal_data');

-- Roles other than the engine hold no grants on business tables: even WITH
-- the setting, the write fails on grants.
create role erp_pgtap_t44 nologin; -- rolled back with the test
grant usage on schema extensions to erp_pgtap_t44; -- pgTAP functions
set local role erp_pgtap_t44;
select set_config('app.anonymize_entity', 't44.Doc', true);
select throws_ok(
  $$update t44.doc set email = 'mallory@example.com'$$,
  '42501', null, 'a role without business grants cannot write business tables even with the setting');
reset role;
select set_config('app.anonymize_entity', '', true);

select * from finish();
rollback;
