-- pgTAP: worker job runtime tables (issue #30, ARCHITECTURE.md §10.5, §13.3).
-- handler_deliveries is engine-only (only the engine transaction path may
-- record a delivery); dead_letters and schedule_state are worker-writable
-- infrastructure. The worker role still touches no business table (see 007).
begin;
select plan(26);

select has_table('events', 'handler_deliveries', 'handler_deliveries exists');
select has_table('events', 'dead_letters', 'dead_letters exists');
select has_table('events', 'schedule_state', 'schedule_state exists');

select has_pk('events', 'handler_deliveries', 'deliveries keyed by (tenant, handler, event)');
select has_pk('events', 'dead_letters', 'dead_letters has a surrogate key');
select has_pk('events', 'schedule_state', 'schedule_state keyed by (schedule, tenant)');

select is(
  (select relrowsecurity and relforcerowsecurity from pg_class
    where oid = 'events.handler_deliveries'::regclass),
  true, 'handler_deliveries has RLS enabled and forced');
select is(
  (select relrowsecurity and relforcerowsecurity from pg_class
    where oid = 'events.dead_letters'::regclass),
  true, 'dead_letters has RLS enabled and forced');
select is(
  (select relrowsecurity and relforcerowsecurity from pg_class
    where oid = 'events.schedule_state'::regclass),
  true, 'schedule_state has RLS enabled and forced');

select table_privs_are('events', 'handler_deliveries', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine owns handler_deliveries');
select table_privs_are('events', 'dead_letters', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine owns dead_letters');
select table_privs_are('events', 'schedule_state', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine owns schedule_state');

select table_privs_are('events', 'handler_deliveries', 'erp_worker',
  array[]::text[], 'worker has no privileges on handler_deliveries');
select table_privs_are('events', 'dead_letters', 'erp_worker',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'worker manages dead_letters');
select table_privs_are('events', 'schedule_state', 'erp_worker',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'worker manages schedule_state');

select ok(not has_table_privilege('public', 'events.handler_deliveries',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on handler_deliveries');
select ok(not has_table_privilege('public', 'events.dead_letters',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on dead_letters');
select ok(not has_table_privilege('public', 'events.schedule_state',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on schedule_state');

-- Scheduler fan-out reads tenant ids only.
select ok(
  has_column_privilege('erp_worker', 'core.tenant', 'id', 'SELECT'),
  'worker can read tenant ids');
select ok(
  not has_column_privilege('erp_worker', 'core.tenant', 'name', 'SELECT'),
  'worker cannot read tenant names');

-- pgTAP helpers run as the current role; rolled back with the test.
grant usage on schema extensions to erp_worker;
grant usage on schema extensions to erp_engine;
set local role erp_worker;
select throws_ok(
  $$insert into core.tenant (name, slug) values ('Evil', 'evil')$$,
  '42501', null, 'worker cannot insert tenants');
reset role;

-- Seed two tenants' delivery rows as the table owner (bypasses RLS).
insert into events.handler_deliveries (tenant_id, handler, event_id) values
  ('aaaaaaaa-0000-0000-0000-000000000001', 'test.handler', '11111111-0000-0000-0000-000000000001'),
  ('bbbbbbbb-0000-0000-0000-000000000002', 'test.handler', '22222222-0000-0000-0000-000000000002');

-- Engine scoped to tenant A sees only tenant A.
set local role erp_engine;
select set_config('app.tenant_id', 'aaaaaaaa-0000-0000-0000-000000000001', true);
select is_empty(
  $$select 1 from events.handler_deliveries
     where tenant_id = 'bbbbbbbb-0000-0000-0000-000000000002'$$,
  'engine scoped to tenant A cannot read tenant B deliveries');
select throws_ok(
  $$insert into events.handler_deliveries (tenant_id, handler, event_id) values
     ('bbbbbbbb-0000-0000-0000-000000000002', 'test.handler', '33333333-0000-0000-0000-000000000003')$$,
  '42501', null, 'engine scoped to tenant A cannot record tenant B deliveries');
reset role;

-- Worker manages dead letters but cannot read deliveries.
set local role erp_worker;
select lives_ok(
  $$insert into events.dead_letters (tenant_id, queue, handler, message, last_error) values
     ('aaaaaaaa-0000-0000-0000-000000000001', 'events', 'test.handler',
      '{"event_id": "11111111-0000-0000-0000-000000000001"}', 'boom')$$,
  'worker can file a dead letter');
select is(
  (select count(*)::int from events.dead_letters
    where tenant_id = 'aaaaaaaa-0000-0000-0000-000000000001'),
  1, 'worker reads back the dead letter');
select throws_ok(
  $$select 1 from events.handler_deliveries$$,
  '42501', null, 'worker cannot read handler_deliveries');

select * from finish();
rollback;
