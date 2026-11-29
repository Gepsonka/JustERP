-- pgTAP: queue.* function semantics (issue #325, ARCHITECTURE.md §13.3).
--
-- Covers the plain-Postgres transport behind the worker: send/read with a
-- visibility timeout, delayed sends, archive/delete/pop, create, unknown
-- queues, concurrent readers (two sessions: the second connection goes
-- through dblink, so SKIP LOCKED is exercised for real) and the grant
-- edges (the engine cannot read queues, anon/authenticated cannot touch
-- the schema). Everything runs in one rolled-back transaction, except the
-- dblink session: its sends commit over there, so the concurrency probe
-- deletes its own message again before the end.
begin;
create extension if not exists dblink;
select plan(38);

-- A fresh queue is usable end to end, and creating it twice is safe.
select lives_ok(
  $$select queue.create('pgtap_probe')$$,
  'create registers a queue');
select has_table('queue', 'q_pgtap_probe', 'created queue table exists');
select has_table('queue', 'a_pgtap_probe', 'created archive table exists');
select lives_ok(
  $$select queue.create('pgtap_probe')$$,
  'create is idempotent');

-- Default privileges cover queues created later: the worker sends without
-- any extra grant round-trip.
set local role erp_worker;
select lives_ok(
  $$select queue.send('pgtap_probe', '{"blk": "w"}'::jsonb)$$,
  'worker sends on a newly created queue');
reset role;
select queue.delete('pgtap_probe',
  (select msg_id from queue.q_pgtap_probe where message = '{"blk": "w"}'::jsonb));

-- A read claims one message, bumps read_ct and pushes vt into the future.
select queue.send('pgtap_probe', '{"blk": "shape"}');
select ok((
  select r.read_ct = 1
     and r.message = '{"blk": "shape"}'::jsonb
     and r.enqueued_at is not null
     and r.vt > now()
    from queue.read('pgtap_probe', 60, 10) as r
   where r.message = '{"blk": "shape"}'::jsonb
), 'read claims one visible message with a fresh read_ct and vt');
select queue.archive('pgtap_probe',
  (select msg_id from queue.q_pgtap_probe where message = '{"blk": "shape"}'::jsonb));

-- A claimed message stays invisible until its visibility timeout expires,
-- then reappears for redelivery.
select queue.send('pgtap_probe', '{"blk": "vt"}');
select is(
  (select count(*)::int from queue.read('pgtap_probe', 1, 10) as r
    where r.message = '{"blk": "vt"}'::jsonb),
  1, 'first read claims the message');
select is(
  (select count(*)::int from queue.read('pgtap_probe', 60, 10) as r
    where r.message = '{"blk": "vt"}'::jsonb),
  0, 'claimed message stays invisible until vt expires');
select pg_sleep(1.2);
select is(
  (select r.read_ct from queue.read('pgtap_probe', 60, 10) as r
    where r.message = '{"blk": "vt"}'::jsonb),
  2, 'message reappears after its visibility timeout');
select queue.archive('pgtap_probe',
  (select msg_id from queue.q_pgtap_probe where message = '{"blk": "vt"}'::jsonb));

-- A delayed send lands with a future vt and stays invisible until then.
select queue.send('pgtap_probe', '{"blk": "delay"}', 120);
select is(
  (select count(*)::int from queue.read('pgtap_probe', 60, 10) as r
    where r.message = '{"blk": "delay"}'::jsonb),
  0, 'delayed send stays invisible until its delay passes');
select ok((
  select q.vt > now() + interval '60 seconds'
    from queue.q_pgtap_probe as q
   where q.message = '{"blk": "delay"}'::jsonb
), 'delayed send lands with a future vt');

-- Archive moves the row (traceability over silent drops); unknown ids fail
-- soft with false.
select queue.send('pgtap_probe', '{"blk": "arc"}');
select ok((
  select queue.archive('pgtap_probe',
    (select msg_id from queue.q_pgtap_probe where message = '{"blk": "arc"}'::jsonb))
), 'archive moves the message');
select is(
  (select count(*)::int from queue.a_pgtap_probe
    where message = '{"blk": "arc"}'::jsonb and archived_at is not null),
  1, 'archived message lands in the archive table');
select is(
  (select count(*)::int from queue.q_pgtap_probe
    where message = '{"blk": "arc"}'::jsonb),
  0, 'archived message leaves the queue table');
select is(
  (select queue.archive('pgtap_probe', -1)),
  false, 'archive of an unknown id returns false');

-- Delete removes without archiving; unknown ids fail soft with false.
select queue.send('pgtap_probe', '{"blk": "del"}');
select ok((
  select queue.delete('pgtap_probe',
    (select msg_id from queue.q_pgtap_probe where message = '{"blk": "del"}'::jsonb))
), 'delete removes the message');
select is(
  (select count(*)::int from queue.q_pgtap_probe
    where message = '{"blk": "del"}'::jsonb),
  0, 'deleted message leaves the queue table');
select is(
  (select count(*)::int from queue.a_pgtap_probe
    where message = '{"blk": "del"}'::jsonb),
  0, 'deleted message never reaches the archive table');
select is(
  (select queue.delete('pgtap_probe', -1)),
  false, 'delete of an unknown id returns false');

-- Pop takes the oldest visible message off the queue (no archive copy)
-- and reports empty with no row.
select queue.send('pgtap_probe', '{"blk": "pop1"}');
select queue.send('pgtap_probe', '{"blk": "pop2"}');
select ok((
  select r.message = '{"blk": "pop1"}'::jsonb from queue.pop('pgtap_probe') as r
), 'pop returns the oldest visible message');
select is(
  (select count(*)::int from queue.q_pgtap_probe
    where message = '{"blk": "pop1"}'::jsonb),
  0, 'popped message leaves the queue table');
select is(
  (select count(*)::int from queue.a_pgtap_probe
    where message = '{"blk": "pop1"}'::jsonb),
  0, 'popped message never reaches the archive table');
select ok((
  select r.message = '{"blk": "pop2"}'::jsonb from queue.pop('pgtap_probe') as r
), 'pop takes the next message');
select is(
  (select count(*)::int from queue.pop('pgtap_probe')),
  0, 'pop on an empty queue returns no row');

-- Unknown queues and bad arguments fail fast with 22023, never with a
-- missing-relation error.
select throws_ok(
  $$select queue.send('no_such_queue', '{}')$$,
  '22023', null, 'send to an unknown queue fails');
select throws_ok(
  $$select * from queue.read('no_such_queue', 60, 10)$$,
  '22023', null, 'read from an unknown queue fails');
select throws_ok(
  $$select queue.archive('no_such_queue', 1)$$,
  '22023', null, 'archive on an unknown queue fails');
select throws_ok(
  $$select queue.delete('no_such_queue', 1)$$,
  '22023', null, 'delete on an unknown queue fails');
select throws_ok(
  $$select * from queue.pop('no_such_queue')$$,
  '22023', null, 'pop on an unknown queue fails');
select throws_ok(
  $$select queue.create('not a queue!')$$,
  '22023', null, 'create rejects malformed names');
select throws_ok(
  $$select * from queue.read('pgtap_probe', 60, 0)$$,
  '22023', null, 'read rejects a non-positive qty');
select throws_ok(
  $$select * from queue.read('pgtap_probe', -1, 10)$$,
  '22023', null, 'read rejects a negative visibility timeout');

-- Two sessions never get the same message: this session claims the row
-- (locked in this transaction) while the dblink session probes the same
-- queue with SKIP LOCKED and sees nothing. The probe read uses vt 0 so it
-- leaves no visibility debt behind on any other message it might see.
select dblink_connect('qconc', 'dbname=' || current_database());
savepoint conc;
select * from dblink('qconc',
  $q$select queue.send('events', '{"conc": 1}'::jsonb)$q$) as t(msg_id bigint);
select is(
  (select count(*)::int from queue.read('events', 60, 10) as r
    where r.message = '{"conc": 1}'::jsonb),
  1, 'first session claims the message');
select is(
  (select c::integer from dblink('qconc',
    'select count(*) from queue.read(''events'', 0, 10)') as t(c bigint)),
  0, 'second session never gets the same message');
rollback to savepoint conc;
select * from dblink('qconc',
  $q$select queue.delete('events',
    (select msg_id from queue.q_events where message = '{"conc": 1}'::jsonb))$q$) as t(deleted boolean);
select is(
  (select count(*)::int from queue.q_events where message = '{"conc": 1}'::jsonb),
  0, 'concurrency probe leaves no message behind');
release savepoint conc;
select dblink_disconnect('qconc');

-- The engine cannot read queues; clients cannot touch the schema at all.
set local role erp_engine;
select throws_ok(
  $$select * from queue.read('default', 60, 10)$$,
  '42501', null, 'engine cannot read queues');
reset role;
select ok(
  not has_schema_privilege('anon', 'queue', 'USAGE'),
  'anon cannot touch the queue schema');
select ok(
  not has_schema_privilege('authenticated', 'queue', 'USAGE'),
  'authenticated cannot touch the queue schema');

select * from finish();
rollback;
