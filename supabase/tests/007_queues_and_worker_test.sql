-- pgTAP: plain-Postgres queues and the erp_worker role (ARCHITECTURE.md §13.1, §13.3).
-- The dispatcher reads events.outbox across tenants but must not read any
-- business table, and clients must not touch queues directly. The one
-- exception is core.tenant (id, status): the @scheduled fan-out needs the
-- tenant list (issue #30), so the worker reads exactly those two columns.
--
-- Queue isolation: the worker sends, reads, archives and deletes; the
-- engine may only send to the queues it sends to now (``default`` and
-- ``webhooks``, granted by the notifications and webhooks module
-- migrations — every pgTAP flow installs all modules before running);
-- anon/authenticated touch nothing.
begin;
select plan(60);

-- Queues: one table pair per consumer type, logged tables that survive a
-- crash, registered in queue.queues. No extension beyond pgcrypto.
select is(
  (select count(*)::int from queue.queues
    where name in ('default', 'long', 'events', 'webhooks')),
  4, 'queues default, long, events, webhooks exist');
select has_table('queue', 'q_events', 'events queue table exists');
select has_table('queue', 'a_events', 'events archive table exists');
select is(
  (select count(*)::int from queue.queues),
  4, 'exactly four queues are registered');
select results_eq(
  $$select name from queue.queues order by 1$$,
  $$values ('default'), ('events'), ('long'), ('webhooks')$$,
  'the four platform queues are registered by name');
select is(
  (select count(*)::int from pg_proc p
    join pg_namespace n on n.oid = p.pronamespace
    join pg_language l on l.oid = p.prolang
   where n.nspname = 'queue' and l.lanname not in ('plpgsql', 'sql')),
  0, 'queue functions are plain SQL: no extension needed');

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

-- Queue functions: send/read/archive/delete plus the internal name check
-- for the worker; the engine sends only (granted by the notifications and
-- webhooks module migrations, installed before pgTAP runs); destructive
-- queue functions stay owner-only.
select ok(
  has_function_privilege('erp_worker', 'queue.send(text, jsonb, integer)', 'EXECUTE'),
  'worker can execute queue.send');
select ok(
  has_function_privilege('erp_worker', 'queue.read(text, integer, integer)', 'EXECUTE'),
  'worker can execute queue.read');
select ok(
  has_function_privilege('erp_worker', 'queue.archive(text, bigint)', 'EXECUTE'),
  'worker can execute queue.archive');
select ok(
  has_function_privilege('erp_worker', 'queue.delete(text, bigint)', 'EXECUTE'),
  'worker can execute queue.delete');
select ok(
  has_function_privilege('erp_worker', 'queue.validate_queue_name(text)', 'EXECUTE'),
  'worker can execute queue.validate_queue_name');
select ok(
  not has_function_privilege('erp_worker', 'queue.pop(text)', 'EXECUTE'),
  'worker cannot execute queue.pop');
select ok(
  not has_function_privilege('erp_worker', 'queue.create(text)', 'EXECUTE'),
  'worker cannot execute queue.create');

select ok(
  has_function_privilege('erp_engine', 'queue.send(text, jsonb, integer)', 'EXECUTE'),
  'engine can execute queue.send (module grant)');
select ok(
  has_function_privilege('erp_engine', 'queue.validate_queue_name(text)', 'EXECUTE'),
  'engine can execute queue.validate_queue_name (module grant)');
select ok(
  not has_function_privilege('erp_engine', 'queue.read(text, integer, integer)', 'EXECUTE'),
  'engine cannot execute queue.read');
select ok(
  not has_function_privilege('erp_engine', 'queue.archive(text, bigint)', 'EXECUTE'),
  'engine cannot execute queue.archive');
select ok(
  not has_function_privilege('erp_engine', 'queue.delete(text, bigint)', 'EXECUTE'),
  'engine cannot execute queue.delete');
select ok(
  not has_function_privilege('erp_engine', 'queue.pop(text)', 'EXECUTE'),
  'engine cannot execute queue.pop');
select ok(
  not has_function_privilege('erp_engine', 'queue.create(text)', 'EXECUTE'),
  'engine cannot execute queue.create');

select ok(
  not has_function_privilege('anon', 'queue.send(text, jsonb, integer)', 'EXECUTE'),
  'anon cannot execute queue.send');
select ok(
  not has_function_privilege('authenticated', 'queue.send(text, jsonb, integer)', 'EXECUTE'),
  'authenticated cannot execute queue.send');
select ok(
  not has_schema_privilege('anon', 'queue', 'USAGE'),
  'anon cannot use the queue schema');
select ok(
  not has_schema_privilege('authenticated', 'queue', 'USAGE'),
  'authenticated cannot use the queue schema');

select table_privs_are('queue', 'q_events', 'anon',
  array[]::text[], 'anon has no privileges on queue tables');
select table_privs_are('queue', 'q_events', 'authenticated',
  array[]::text[], 'authenticated has no privileges on queue tables');
select table_privs_are('queue', 'a_events', 'anon',
  array[]::text[], 'anon has no privileges on archive tables');
select table_privs_are('queue', 'a_events', 'authenticated',
  array[]::text[], 'authenticated has no privileges on archive tables');
select table_privs_are('queue', 'q_events', 'erp_engine',
  array[]::text[], 'engine has no privileges on the events queue');
select table_privs_are('queue', 'q_long', 'erp_engine',
  array[]::text[], 'engine has no privileges on the long queue');
select table_privs_are('queue', 'a_events', 'erp_engine',
  array[]::text[], 'engine has no privileges on archive tables');
select table_privs_are('queue', 'q_webhooks', 'erp_engine',
  array['INSERT'],
  'engine holds only INSERT on the webhooks queue table (plus a'
  ' column-scoped SELECT on msg_id for insert ... returning)');
select table_privs_are('queue', 'q_events', 'erp_worker',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'],
  'worker owns the queue-table lifecycle');
select table_privs_are('queue', 'queues', 'erp_worker',
  array[]::text[], 'worker has no privileges on the queue registry');

-- Identity sequences need USAGE on top of the table grants: the send path
-- runs as the caller (security invoker), so nextval must be permitted.
select ok(
  has_sequence_privilege('erp_worker', 'queue.q_events_msg_id_seq', 'USAGE'),
  'worker can advance the events message id sequence');

-- The engine sends only to its own queues (module grants on default and
-- webhooks); any other queue fails closed on the missing table privilege.
-- pgTAP helpers run as the current role; rolled back with the test.
grant usage on schema extensions to erp_engine;
set local role erp_engine;
select lives_ok(
  $$select queue.send('default', '{"t": 1}'::jsonb)$$,
  'engine can send to the default queue');
select throws_ok(
  $$select queue.send('events', '{"t": 1}'::jsonb)$$,
  '42501', null, 'engine cannot send to the events queue');
select throws_ok(
  $$select message from queue.q_default$$,
  '42501', null, 'engine cannot read queued payloads');
select throws_ok(
  $$select message from queue.q_webhooks$$,
  '42501', null, 'engine cannot read webhook payloads');
select throws_ok(
  $$select * from queue.read('default', 60, 10)$$,
  '42501', null, 'engine cannot read queues');
reset role;

select * from finish();
rollback;
