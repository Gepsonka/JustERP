-- pgTAP: worker job runtime tables (issue #30, ARCHITECTURE.md §10.5, §13.3).
-- handler_deliveries records engine deliveries; dead_letters and
-- schedule_state are worker infrastructure. No client role reaches any of
-- them.
begin;
select plan(11);

select has_table('events', 'handler_deliveries', 'handler_deliveries exists');
select has_table('events', 'dead_letters', 'dead_letters exists');
select has_table('events', 'schedule_state', 'schedule_state exists');

select has_pk('events', 'handler_deliveries', 'deliveries keyed by (tenant, handler, event)');
select has_pk('events', 'dead_letters', 'dead_letters has a surrogate key');
select has_pk('events', 'schedule_state', 'schedule_state keyed by (schedule, tenant)');

select ok(not has_table_privilege('public', 'events.handler_deliveries',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on handler_deliveries');
select ok(not has_table_privilege('public', 'events.dead_letters',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on dead_letters');
select ok(not has_table_privilege('public', 'events.schedule_state',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on schedule_state');

-- The worker files dead letters and reads them back.
select lives_ok(
  $$insert into events.dead_letters (tenant_id, queue, handler, message, last_error) values
     ('aaaaaaaa-0000-0000-0000-000000000001', 'events', 'test.handler',
      '{"event_id": "11111111-0000-0000-0000-000000000001"}', 'boom')$$,
  'worker can file a dead letter');
select is(
  (select count(*)::int from events.dead_letters
    where tenant_id = 'aaaaaaaa-0000-0000-0000-000000000001'),
  1, 'worker reads back the dead letter');

select * from finish();
rollback;
