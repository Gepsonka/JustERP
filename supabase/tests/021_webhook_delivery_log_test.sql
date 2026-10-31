-- pgTAP: outbound webhook storage (issue #55, ARCHITECTURE.md §13.4).
--
-- events.delivery_log is the admin-visible retry ledger: one row per
-- subscription × event, tenant-scoped with forced RLS, writable only by
-- erp_engine (the fan-out handler and deliver job run as the engine).
-- core.webhook_secret holds signing ciphertext outside any metadata
-- entity, so the generic read API can never return it. Cleanup triggers
-- on core.webhook_subscription park in-flight rows as dead when a
-- subscription is disabled or deleted.
begin;
select plan(25);

select has_table('events', 'delivery_log', 'delivery_log exists');
select has_table('core', 'webhook_secret', 'webhook_secret exists');

select ok(
  (select relforcerowsecurity from pg_class
    where oid = 'events.delivery_log'::regclass),
  'delivery_log has forced RLS');
select ok(
  (select relforcerowsecurity from pg_class
    where oid = 'core.webhook_secret'::regclass),
  'webhook_secret has forced RLS');

select table_privs_are('events', 'delivery_log', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'],
  'engine owns the delivery log lifecycle');
select table_privs_are('core', 'webhook_secret', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'],
  'engine owns the secret rows');
select table_privs_are('events', 'delivery_log', 'anon',
  array[]::text[], 'anon has no delivery log privileges');
select table_privs_are('events', 'delivery_log', 'authenticated',
  array[]::text[], 'authenticated has no delivery log privileges');
select table_privs_are('core', 'webhook_secret', 'anon',
  array[]::text[], 'anon has no secret privileges');
select table_privs_are('core', 'webhook_secret', 'authenticated',
  array[]::text[], 'authenticated has no secret privileges');

select ok(
  has_function_privilege('erp_engine', 'pgmq.send(text, jsonb)', 'EXECUTE'),
  'engine can enqueue delivery jobs');
select ok(
  has_function_privilege('erp_engine', 'pgmq.send(text, jsonb, integer)', 'EXECUTE'),
  'engine can enqueue delayed delivery retries');

select is(
  (select count(*)::int from meta.entity where key = 'core.WebhookSecret'),
  0, 'the secret table has no metadata entity (never in the generic API)');

-- Tenant isolation + lifecycle, exercised as the table owner with
-- app.tenant_id scoping (the engine role's own policies apply).
insert into core.webhook_subscription
  (id, tenant_id, name, title, target_url, event_types, active)
values
  ('aaaaaaaa-0000-0000-0000-000000000001', 'bbbbbbbb-0000-0000-0000-000000000001',
   'WH55-T1', 'Tenant one hook', 'https://one.example/hook', '{"crm.Customer.created"}', true),
  ('aaaaaaaa-0000-0000-0000-000000000002', 'bbbbbbbb-0000-0000-0000-000000000002',
   'WH55-T2', 'Tenant two hook', 'https://two.example/hook', '{"*"}', true);
insert into events.delivery_log
  (tenant_id, subscription_id, event_id, delivery_id, event_type, status, attempts)
values
  ('bbbbbbbb-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001',
   'cccccccc-0000-0000-0000-000000000001', 'dddddddd-0000-0000-0000-000000000001',
   'crm.Customer.created', 'pending', 0),
  ('bbbbbbbb-0000-0000-0000-000000000002', 'aaaaaaaa-0000-0000-0000-000000000002',
   'cccccccc-0000-0000-0000-000000000002', 'dddddddd-0000-0000-0000-000000000002',
   'crm.Customer.created', 'pending', 0);

-- Tenant isolation + lifecycle. pgTAP runs as a superuser (RLS never
-- applies), so drop to the engine role first like 007 does, then scope
-- with app.tenant_id the way request transactions do.
grant usage on schema extensions to erp_engine;
set local role erp_engine;
select lives_ok(
  $$select set_config('app.tenant_id', 'bbbbbbbb-0000-0000-0000-000000000001', true)$$,
  'tenant context applies');
select is(
  (select count(*)::int from events.delivery_log),
  1, 'a tenant sees only its own delivery rows');
select is(
  (select status from events.delivery_log),
  'pending', 'the visible row is the tenant''s own pending delivery');

select throws_ok(
  $$insert into events.delivery_log
     (tenant_id, subscription_id, event_id, delivery_id, event_type)
     values ('bbbbbbbb-0000-0000-0000-000000000002',
             'aaaaaaaa-0000-0000-0000-000000000002',
             'cccccccc-0000-0000-0000-000000000003',
             'dddddddd-0000-0000-0000-000000000003', 'crm.Customer.created')$$,
  '42501', null, 'a tenant cannot plant rows for another tenant');

select throws_ok(
  $$insert into events.delivery_log
     (tenant_id, subscription_id, event_id, delivery_id, event_type)
     values ('bbbbbbbb-0000-0000-0000-000000000001',
             'aaaaaaaa-0000-0000-0000-000000000001',
             'cccccccc-0000-0000-0000-000000000001',
             'dddddddd-0000-0000-0000-000000000004', 'crm.Customer.created')$$,
  '23505', null, 'one delivery row per subscription and event');

select throws_ok(
  $$update events.delivery_log set status = 'bogus'
     where delivery_id = 'dddddddd-0000-0000-0000-000000000001'$$,
  '23514', null, 'delivery status is constrained to the lifecycle');

-- Disabling parks in-flight rows as dead; deleting does the same.
select lives_ok(
  $$update core.webhook_subscription set active = false
     where id = 'aaaaaaaa-0000-0000-0000-000000000001'$$,
  'disabling a subscription is allowed');
select is(
  (select status from events.delivery_log
    where delivery_id = 'dddddddd-0000-0000-0000-000000000001'),
  'dead', 'disabling stops the pending delivery');

select lives_ok(
  $$delete from core.webhook_subscription
     where id = 'aaaaaaaa-0000-0000-0000-000000000001'$$,
  'deleting a subscription is allowed');

select lives_ok(
  $$select set_config('app.tenant_id', 'bbbbbbbb-0000-0000-0000-000000000002', true)$$,
  'second tenant context applies');
select is(
  (select status from events.delivery_log),
  'pending', 'the other tenant''s delivery is untouched');

select results_eq(
  $$select count(*)::int from core.webhook_secret$$,
  $$values (0)$$,
  'no secrets are created by these lifecycle probes');

reset role;

rollback;
