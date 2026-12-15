-- pgTAP: personal_data flag and the anonymization exception (issue #71).
--
-- `meta.field.personal_data` flags GDPR personal data (§19): the metadata
-- sync carries it from `personal_data: true` in entity YAML, and the
-- anonymization service (optional module code, never kernel code) is the
-- ONLY writer the `core.enforce_lifecycle_immutable` guard lets touch
-- submitted/cancelled rows -- and then only for `personal_data` columns and
-- custom keys, with `docstatus` pinned, after the service set the
-- transaction-local `app.anonymize_entity` setting to the entity key.
-- Every other column (ledger amounts included) stays immutable, deletes
-- stay rejected, and client roles hold no grants on business tables, so
-- the setting is unreachable through the API (no endpoint exposes
-- set_config, and every API write runs as erp_engine after the permission
-- check, never as the client role). The child-table guard carries the
-- same exception for child rows of submitted parents.
-- Run with `erp db test`.
begin;
select plan(28);

-- Catalog: the flag the trigger, the sync and the compiler read.
select has_column('meta', 'field', 'personal_data',
  'meta.field has personal_data');

-- Scratch entity (rolled back): one personal column, one personal custom
-- key, and two ordinary columns standing in for ledger amounts and status.
create schema t44;
select core.create_entity_table('t44', 'doc', false);
alter table t44.doc
  add column email text,
  add column phone text,
  add column amount numeric not null default 0,
  add column status text not null default 'New';
insert into core.tenant (id, name, slug)
  values ('00000000-0000-0000-0000-000000000044', 'T44', 't44-test');
insert into core.tenant (id, name, slug)
  values ('00000000-0000-0000-0000-000000000045', 'T45', 't45-test');
-- The child entity needs the parent's `table` field mapping so the child
-- guard can resolve the parent (migration 0013); it reads `is_child`.
insert into meta.entity (key, module, table_name, label, is_child, definition)
  values ('t44.Doc', 't44', 't44.doc', 'Doc', false,
    '{"entity": "Doc", "fields": [{"name": "lines", "type": "table",'
    ' "target": "t44.Line"}]}'),
         ('t44.Line', 't44', 't44.line', 'Line', true, '{}');
select core.create_entity_table('t44', 'line', true);
alter table t44.line add column label text, add column ssn text;
-- A real ledger table (append-only, no lifecycle): the anonymization
-- window must not open it, even for personal-looking columns.
select core.create_entity_table('t44', 'ledgerentry', false);
alter table t44.ledgerentry
  add column amount numeric not null default 0,
  add column memo text;
select core.apply_ledger_standards('t44', 'ledgerentry');
insert into meta.entity (key, module, table_name, label, is_child, definition)
  values ('t44.LedgerEntry', 't44', 't44.ledgerentry', 'LedgerEntry', false, '{}');
insert into meta.field
  (entity_key, fieldname, module, fieldtype, label, storage, personal_data)
  values
    ('t44.Line', 'label', 't44', 'data', 'Label', 'column', false),
    ('t44.Line', 'ssn', 't44', 'data', 'SSN', 'column', true);
insert into meta.field
  (entity_key, fieldname, module, fieldtype, label, storage, personal_data)
  values
    ('t44.Doc', 'email', 't44', 'data', 'Email', 'column', true),
    ('t44.Doc', 'phone', 't44', 'data', 'Phone', 'column', true),
    ('t44.Doc', 'nickname', 't44', 'data', 'Nickname', 'custom', true),
    ('t44.Doc', 'amount', 't44', 'decimal', 'Amount', 'column', false),
    ('t44.Doc', 'status', 't44', 'data', 'Status', 'column', false);
select is(
  (select count(*)::int from meta.field
    where entity_key = 't44.Doc' and personal_data and is_active), 3,
  'three t44.Doc fields are flagged personal_data');

-- The audit scrub guard exists and stays out of client hands.
select has_trigger('audit', 'change_log', 'change_log_scrub_guard',
  'change_log carries the scrub guard');
select ok(
  not has_function_privilege('public', 'audit.reject_unsafe_change_log_update()', 'execute'),
  'public cannot execute the scrub guard');

-- RLS as the engine role, like the API path.
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', '00000000-0000-0000-0000-000000000044', true);
select set_config('app.user_id', '00000000-0000-0000-0000-000000000046', true);

insert into t44.doc (tenant_id, name, email, phone, amount, status, custom)
  values ('00000000-0000-0000-0000-000000000044', 'DOC-44-1',
    'ada@example.com', '+31-6-12345678', 100, 'New', '{"nickname": "Ada"}');
select set_config('app.tenant_id', '00000000-0000-0000-0000-000000000045', true);
insert into t44.doc (tenant_id, name, email, phone, amount, status, custom)
  values ('00000000-0000-0000-0000-000000000045', 'DOC-44-B',
    'bob@example.com', '+31-6-99999999', 50, 'New', '{"nickname": "Bob"}');
select set_config('app.tenant_id', '00000000-0000-0000-0000-000000000044', true);
insert into t44.line (tenant_id, parent_id, parent_field, idx, label, ssn)
  values ('00000000-0000-0000-0000-000000000044',
    (select id from t44.doc where name = 'DOC-44-1'), 'lines', 0,
    'first', '111-22-3333');
update t44.doc set docstatus = 1 where name = 'DOC-44-1';
select is(
  (select docstatus from t44.doc where name = 'DOC-44-1')::int, 1,
  'scratch document submits to docstatus 1');
insert into t44.ledgerentry (tenant_id, name, amount, memo)
  values ('00000000-0000-0000-0000-000000000044', 'LED-1', 50, 'posting');

-- Without the setting even a personal column stays immutable once submitted.
select throws_ok(
  $$update t44.doc set email = 'x@example.com' where name = 'DOC-44-1'$$,
  'P0001', null, 'submitted: personal column without the setting is rejected');

-- With the setting at the entity key, personal columns and personal
-- custom keys may change on a submitted row.
select set_config('app.anonymize_entity', 't44.Doc', true);
update t44.doc set email = '[redacted]' where name = 'DOC-44-1';
select is(
  (select email from t44.doc where name = 'DOC-44-1'), '[redacted]',
  'anonymization setting: personal column update on a submitted row succeeds');
update t44.doc set custom = '{"nickname": "[redacted]"}' where name = 'DOC-44-1';
select is(
  (select custom->>'nickname' from t44.doc where name = 'DOC-44-1'), '[redacted]',
  'anonymization setting: personal custom key update on a submitted row succeeds');

-- A tenant-declared custom field flagged personal_data joins the allowed
-- custom keys through meta.customization (same tenant, via RLS).
insert into meta.customization (tenant_id, target, kind, payload)
  values ('00000000-0000-0000-0000-000000000044', 't44.Doc', 'custom_field',
    '{"name": "t_note", "type": "data", "personal_data": true}');
update t44.doc set custom = '{"nickname": "[redacted]", "t_note": "call me"}'
  where name = 'DOC-44-1';
select is(
  (select custom->>'t_note' from t44.doc where name = 'DOC-44-1'), 'call me',
  'anonymization setting: tenant personal custom key update succeeds');

-- A child row of a submitted parent opens only through the child-side
-- exception naming the child entity.
select throws_ok(
  $$update t44.line set ssn = '[redacted]'$$,
  'P0001', null, 'child of submitted: personal column without the setting is rejected');
select set_config('app.anonymize_entity', 't44.Line', true);
update t44.line set ssn = '[redacted]';
select is(
  (select ssn from t44.line), '[redacted]',
  'anonymization setting: child personal column update succeeds');
select throws_ok(
  $$update t44.line set label = 'second'$$,
  'P0001', null, 'anonymization: child ordinary column stays immutable');
select set_config('app.anonymize_entity', 't44.Doc', true);
select throws_ok(
  $$update t44.doc set custom = '{"nickname": "x", "t_note": "y", "other": 1}' where name = 'DOC-44-1'$$,
  'P0001', null, 'anonymization: unflagged tenant custom key stays immutable');

-- Every other column stays immutable with the window open: the ordinary
-- column (a ledger amount stand-in), the status, and mixed writes.
select throws_ok(
  $$update t44.doc set amount = 0 where name = 'DOC-44-1'$$,
  'P0001', null, 'anonymization: ledger amount column stays immutable');
select throws_ok(
  $$update t44.doc set status = 'Void' where name = 'DOC-44-1'$$,
  'P0001', null, 'anonymization: ordinary column stays immutable');
select throws_ok(
  $$update t44.doc set email = '[redacted-2]', amount = 0 where name = 'DOC-44-1'$$,
  'P0001', null, 'anonymization: mixed personal and ledger write is rejected');
select throws_ok(
  $$update t44.doc set custom = '{"nickname": "x", "tier": "gold"}' where name = 'DOC-44-1'$$,
  'P0001', null, 'anonymization: non-personal custom key stays immutable');

-- A real ledger table never opens: the ledger guard has no exception.
select throws_ok(
  $$update t44.ledgerentry set amount = 0 where name = 'LED-1'$$,
  'P0001', null, 'anonymization: ledger entries stay append-only under the setting');

-- The other tenant's rows are untouched by this tenant's setting, and
-- tenant B's own window updates tenant B's row (a read-only check would
-- pass even with the tenant isolation policy dropped).
select set_config('app.tenant_id', '00000000-0000-0000-0000-000000000045', true);
select is(
  (select email from t44.doc where name = 'DOC-44-B'), 'bob@example.com',
  'anonymization: other tenant rows are untouched');
select set_config('app.anonymize_entity', 't44.Doc', true);
update t44.doc set email = '[redacted-b]' where name = 'DOC-44-B';
select is(
  (select email from t44.doc where name = 'DOC-44-B'), '[redacted-b]',
  'anonymization: tenant B row updates under its own window');
select set_config('app.anonymize_entity', '', true);
select set_config('app.tenant_id', '00000000-0000-0000-0000-000000000044', true);

-- A setting naming another entity, or a lifecycle transition alongside the
-- write, does not open the exception.
select set_config('app.anonymize_entity', 'other.Entity', true);
select throws_ok(
  $$update t44.doc set phone = '[redacted]' where name = 'DOC-44-1'$$,
  'P0001', null, 'anonymization: setting for another entity is ignored');
select set_config('app.anonymize_entity', 't44.Doc', true);
select throws_ok(
  $$update t44.doc set docstatus = 2, phone = '[redacted]' where name = 'DOC-44-1'$$,
  'P0001', null, 'anonymization: cancel cannot smuggle a data change');
select throws_ok(
  $$delete from t44.doc where name = 'DOC-44-1'$$,
  'P0001', null, 'anonymization: hard delete stays rejected');
select set_config('app.anonymize_entity', '', true);

-- Cancelled rows follow the same rule: personal only, with the setting.
update t44.doc set docstatus = 2 where name = 'DOC-44-1';
select is(
  (select docstatus from t44.doc where name = 'DOC-44-1')::int, 2,
  'scratch document cancels to docstatus 2');
select throws_ok(
  $$update t44.doc set phone = '[redacted]' where name = 'DOC-44-1'$$,
  'P0001', null, 'cancelled: personal column without the setting is rejected');
select set_config('app.anonymize_entity', 't44.Doc', true);
update t44.doc set phone = '[redacted]' where name = 'DOC-44-1';
select is(
  (select phone from t44.doc where name = 'DOC-44-1'), '[redacted]',
  'anonymization setting: personal column update on a cancelled row succeeds');
select throws_ok(
  $$update t44.doc set amount = 0 where name = 'DOC-44-1'$$,
  'P0001', null, 'anonymization: ledger amount stays immutable on cancelled rows');
select set_config('app.anonymize_entity', '', true);

-- Roles other than the engine hold no grants on business tables: even WITH
-- the setting, the write fails on grants, so the setting is unreachable
-- through the API (no endpoint exposes set_config, and every API write runs
-- as erp_engine after the permission check).
reset role;
grant usage on schema extensions to erp_auth; -- pgTAP functions; rolled back with the test
set local role erp_auth;
select set_config('app.tenant_id', '00000000-0000-0000-0000-000000000044', true);
select set_config('app.anonymize_entity', 't44.Doc', true);
select throws_ok(
  $$update t44.doc set email = 'mallory@example.com' where name = 'DOC-44-1'$$,
  '42501', null, 'a role without business grants (erp_auth) cannot write business tables even with the setting');
reset role;
-- Clear the deliberately-set client window: the probe below pins the
-- reset discipline (every set pairs with a reset; a fresh window rejects).
select set_config('app.anonymize_entity', '', true);

-- Cross-transaction leak freedom is proven in pytest (a single pgTAP
-- file is one transaction: clearing the setting here and reading it
-- back empty would prove nothing).
select * from finish();
rollback;
