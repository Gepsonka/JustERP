-- pgTAP: plain-Postgres queues and the events outbox (ARCHITECTURE.md §13.1, §13.3).
-- The dispatcher reads events.outbox across tenants and marks rows
-- dispatched; clients must not touch the outbox or the queues directly
-- (no PUBLIC privileges).
begin;
select plan(15);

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

select ok(not has_table_privilege('public', 'events.outbox',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no outbox privileges');

-- Seed one pending row.
insert into events.outbox (tenant_id, event_type, entity_key, payload) values
  ('aaaaaaaa-0000-0000-0000-000000000001', 'crm.Customer.created', 'crm.Customer', '{}');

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

-- Queue operations run in the engine (erp_core.queue, issue #361). The
-- schema holds no functions.
select is(
  (select count(*)::int from pg_proc where pronamespace = 'queue'::regnamespace),
  0, 'the queue schema holds no functions');

select ok(
  not has_schema_privilege('public', 'queue', 'USAGE'),
  'public cannot use the queue schema');

select ok(not has_table_privilege('public', 'queue.q_events',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on queue tables');
select ok(not has_table_privilege('public', 'queue.a_events',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on archive tables');

select lives_ok(
  $$insert into queue.q_default (vt, message) values (clock_timestamp(), '{"t": 1}')
    returning msg_id$$,
  'engine can send to the default queue');

select * from finish();
rollback;
