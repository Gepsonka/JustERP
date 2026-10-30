-- pgTAP: pgmq queues and the erp_worker role (ARCHITECTURE.md §13.1, §13.3).
-- The dispatcher reads events.outbox across tenants but must not read any
-- business table, and clients must not touch queues directly. The one
-- exception is core.tenant (id, status): the @scheduled fan-out needs the
-- tenant list (issue #30), so the worker reads exactly those two columns.
begin;
select plan(33);

-- Queues: one per consumer type, logged tables that survive a crash.
select has_extension('pgmq', 'pgmq extension is installed');
select is(
  (select count(*)::int from pgmq.meta
    where queue_name in ('default', 'long', 'events', 'webhooks')),
  4, 'queues default, long, events, webhooks exist');
select has_table('pgmq', 'q_events', 'events queue table exists');
select has_table('pgmq', 'a_events', 'events archive table exists');

-- Worker role: login, never bypassrls.
select is(
  (select rolcanlogin from pg_roles where rolname = 'erp_worker'),
  true, 'erp_worker can log in');
select is(
  (select rolbypassrls from pg_roles where rolname = 'erp_worker'),
  false, 'erp_worker does not bypass RLS');

-- Outbox grants: SELECT on the table, UPDATE scoped to dispatched_at only
-- (a column grant does not show up as a table privilege).
select table_privs_are('events', 'outbox', 'erp_worker',
  array['SELECT'], 'worker can select the outbox');
select ok(
  has_column_privilege('erp_worker', 'events.outbox', 'dispatched_at', 'UPDATE'),
  'worker can update dispatched_at');
select ok(
  not has_column_privilege('erp_worker', 'events.outbox', 'payload', 'UPDATE'),
  'worker cannot update the payload column');
select ok(
  has_column_privilege('erp_worker', 'events.outbox', 'payload', 'SELECT'),
  'worker can read the payload column');
select table_privs_are('events', 'outbox', 'anon',
  array[]::text[], 'anon has no outbox privileges');
select table_privs_are('core', 'company', 'erp_worker',
  array[]::text[], 'worker has no privileges on core.company');
select table_privs_are('crm', 'customer', 'erp_worker',
  array[]::text[], 'worker has no privileges on crm.customer');

-- Seed one pending row as the table owner (bypasses RLS).
insert into events.outbox (tenant_id, event_type, entity_key, payload) values
  ('aaaaaaaa-0000-0000-0000-000000000001', 'crm.Customer.created', 'crm.Customer', '{}');

-- pgTAP helpers run as the current role; rolled back with the test.
grant usage on schema extensions to erp_worker;
set local role erp_worker;

select is(
  (select count(*)::int from events.outbox
    where tenant_id = 'aaaaaaaa-0000-0000-0000-000000000001' and dispatched_at is null),
  1, 'worker sees the pending row without tenant context');

select lives_ok(
  $$update events.outbox set dispatched_at = now()
     where tenant_id = 'aaaaaaaa-0000-0000-0000-000000000001'$$,
  'worker can mark a row dispatched');
select is(
  (select count(*)::int from events.outbox
    where tenant_id = 'aaaaaaaa-0000-0000-0000-000000000001' and dispatched_at is null),
  0, 'the row is no longer pending');

select throws_ok(
  $$update events.outbox set payload = '{"x": 1}'
     where tenant_id = 'aaaaaaaa-0000-0000-0000-000000000001'$$,
  '42501', null, 'worker cannot rewrite the payload');
select throws_ok(
  $$insert into events.outbox (tenant_id, event_type) values
     ('aaaaaaaa-0000-0000-0000-000000000001', 'crm.Customer.created')$$,
  '42501', null, 'worker cannot insert outbox rows');
select throws_ok(
  $$delete from events.outbox
     where tenant_id = 'aaaaaaaa-0000-0000-0000-000000000001'$$,
  '42501', null, 'worker cannot delete outbox rows');

select throws_ok(
  $$select 1 from core.company$$,
  '42501', null, 'worker cannot read core.company');
select throws_ok(
  $$select 1 from crm.customer$$,
  '42501', null, 'worker cannot read crm.customer');
select lives_ok(
  $$select id, status from core.tenant$$,
  'worker can list tenant ids and statuses for the schedule fan-out');
select throws_ok(
  $$select name from core.tenant$$,
  '42501', null, 'worker cannot read tenant names');
select throws_ok(
  $$select * from core.tenant$$,
  '42501', null, 'worker cannot widen its tenant-column grant');

reset role;

-- pgmq execute: send/read/archive for the worker, nothing for clients,
-- and no destructive queue functions for the worker either.
select ok(
  has_function_privilege('erp_worker', 'pgmq.send(text, jsonb)', 'EXECUTE'),
  'worker can execute pgmq.send');
select ok(
  has_function_privilege('erp_worker', 'pgmq.read(text, integer, integer, jsonb)', 'EXECUTE'),
  'worker can execute pgmq.read');
select ok(
  has_function_privilege('erp_worker', 'pgmq.archive(text, bigint)', 'EXECUTE'),
  'worker can execute pgmq.archive');
select ok(
  not has_function_privilege('erp_worker', 'pgmq.pop(text)', 'EXECUTE'),
  'worker cannot execute pgmq.pop');
select ok(
  not has_function_privilege('erp_worker', 'pgmq.delete(text, bigint)', 'EXECUTE'),
  'worker cannot execute pgmq.delete');
select ok(
  not has_function_privilege('anon', 'pgmq.send(text, jsonb)', 'EXECUTE'),
  'anon cannot execute pgmq.send');
select ok(
  not has_function_privilege('authenticated', 'pgmq.send(text, jsonb)', 'EXECUTE'),
  'authenticated cannot execute pgmq.send');
select table_privs_are('pgmq', 'q_events', 'anon',
  array[]::text[], 'anon has no privileges on queue tables');
select table_privs_are('pgmq', 'q_events', 'authenticated',
  array[]::text[], 'authenticated has no privileges on queue tables');

select * from finish();
rollback;
