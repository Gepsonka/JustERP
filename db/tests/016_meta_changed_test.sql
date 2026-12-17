-- pgTAP: no database-side fan-out in events, meta or queue (issue #361).
-- ``meta_changed`` and the outbox wake-up are published by the engine after
-- commit (erp_core.kernel.meta_changed, erp_core.outbox), the queue
-- operations live in erp_core.queue: the three schemas hold tables only.
-- Run with `erp db test` (rollback at the end keeps the shared DB clean).
begin;
select plan(4);

select is(
  (select count(*)::int from pg_proc
    where pronamespace in ('events'::regnamespace, 'meta'::regnamespace, 'queue'::regnamespace)),
  0, 'events, meta and queue hold no SQL functions');
select is(
  (select count(*)::int from pg_trigger t
    join pg_class c on c.oid = t.tgrelid
    where not t.tgisinternal
      and c.relnamespace in ('events'::regnamespace, 'meta'::regnamespace, 'queue'::regnamespace)),
  0, 'no trigger on an events, meta or queue table');

-- A catalogue write cycle needs nothing from the database beyond the table.
insert into meta.entity (key, module, table_name, label, definition)
  values ('tap.Scratch', 'tap', 'tap.scratch', 'Scratch', '{}');
delete from meta.entity where key = 'tap.Scratch';
select pass('an entity write cycle runs without a trigger');

-- The registry's name rule is a plain CHECK (it was queue.valid_name_format()).
select throws_ok(
  $$insert into queue.queues (name) values ('not a queue!')$$,
  '23514', null, 'the queue registry refuses a malformed name');

select * from finish();
rollback;
