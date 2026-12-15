-- pgTAP: notification tables, isolation and the email lookup (issues #54, #225).
--
-- notifications.notification (one row per recipient) and notifications.notification_email
-- (the worker's outbox) are plain engine tables: tenant-scoped with
-- forced RLS, writable only by erp_engine, invisible to anon and
-- authenticated. notifications.notification_template is a metadata entity with
-- the shared entity standards. notifications.recipient_email resolves a
-- member's address from identity.user without exposing it: it only
-- answers for users holding a role in the given tenant.
begin;
select plan(28);

select has_table('notifications', 'notification_template', 'templates table exists');
select has_table('notifications', 'notification', 'inbox table exists');
select has_table('notifications', 'notification_email', 'email outbox exists');
select has_function('notifications', 'recipient_email', array['uuid', 'uuid'],
  'member email lookup exists');

select ok(
  (select relforcerowsecurity from pg_class where oid = 'notifications.notification'::regclass),
  'inbox has forced RLS');
select ok(
  (select relforcerowsecurity from pg_class where oid = 'notifications.notification_email'::regclass),
  'outbox has forced RLS');

select table_privs_are('notifications', 'notification', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'],
  'engine owns the inbox lifecycle');
select table_privs_are('notifications', 'notification_email', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'],
  'engine owns the outbox lifecycle');
select table_privs_are('notifications', 'notification', 'anon',
  array[]::text[], 'anon has no inbox privileges');
select table_privs_are('notifications', 'notification', 'authenticated',
  array[]::text[], 'authenticated has no inbox privileges');
select table_privs_are('notifications', 'notification_email', 'anon',
  array[]::text[], 'anon has no outbox privileges');
select table_privs_are('notifications', 'notification_email', 'authenticated',
  array[]::text[], 'authenticated has no outbox privileges');
select table_privs_are('queue', 'q_default', 'erp_engine',
  array['INSERT'],
  'engine holds only INSERT on the default queue table (plus a'
  ' column-scoped SELECT on msg_id for insert ... returning)');
select ok(
  has_function_privilege('erp_engine', 'notifications.recipient_email(uuid, uuid)', 'EXECUTE'),
  'engine can resolve member emails');
select ok(
  not has_function_privilege('anon', 'notifications.recipient_email(uuid, uuid)', 'EXECUTE'),
  'anon cannot resolve member emails');

select is(
  (select count(*)::int from meta.entity where key = 'notifications.NotificationTemplate'),
  1, 'templates are a metadata entity (tenant-customizable)');

-- Tenant isolation, exercised as the engine role with app.tenant_id
-- scoping the way request transactions do. The role graph needs real
-- tenant and user rows for its foreign keys.
insert into core.tenant (id, name, slug) values
  ('bbbbbbbb-0000-0000-0000-000000000001', 'T1', 't1'),
  ('bbbbbbbb-0000-0000-0000-000000000002', 'T2', 't2');
select identity.provision_user(v.id::uuid, v.email) from (values
  ('11111111-0000-0000-0000-000000000001', 't1member@t.example', 'x'),
  ('11111111-0000-0000-0000-000000000002', 't2member@t.example', 'x')) as v(id, email, encrypted_password);
insert into core."user" (id, active_tenant_id, display_name) values
  ('11111111-0000-0000-0000-000000000001', 'bbbbbbbb-0000-0000-0000-000000000001', 'T1 member'),
  ('11111111-0000-0000-0000-000000000002', 'bbbbbbbb-0000-0000-0000-000000000002', 'T2 member');
insert into core.role (id, tenant_id, name) values
  ('22222222-0000-0000-0000-000000000001', 'bbbbbbbb-0000-0000-0000-000000000001', 'Sales User');
insert into core.user_role (tenant_id, user_id, role_id) values
  ('bbbbbbbb-0000-0000-0000-000000000001', '11111111-0000-0000-0000-000000000001',
   '22222222-0000-0000-0000-000000000001');

insert into notifications.notification
  (id, tenant_id, user_id, template, subject, body_text)
values
  ('aaaaaaaa-0000-0000-0000-000000000001', 'bbbbbbbb-0000-0000-0000-000000000001',
   '11111111-0000-0000-0000-000000000001', 'comment_mentioned', 'Hi', 'hello'),
  ('aaaaaaaa-0000-0000-0000-000000000002', 'bbbbbbbb-0000-0000-0000-000000000002',
   '11111111-0000-0000-0000-000000000002', 'comment_mentioned', 'Hi', 'hello');

grant usage on schema extensions to erp_engine;
set local role erp_engine;
select lives_ok(
  $$select set_config('app.tenant_id', 'bbbbbbbb-0000-0000-0000-000000000001', true)$$,
  'tenant context applies');
select is(
  (select count(*)::int from notifications.notification),
  1, 'a tenant sees only its own inbox rows');

select throws_ok(
  $$insert into notifications.notification
     (tenant_id, user_id, template, subject, body_text)
     values ('bbbbbbbb-0000-0000-0000-000000000002',
             '11111111-0000-0000-0000-000000000002', 'comment_mentioned', 'Hi', 'x')$$,
  '42501', null, 'a tenant cannot plant inbox rows for another tenant');

select throws_ok(
  $$insert into notifications.notification_email
     (tenant_id, notification_id, to_user_id, to_email, subject, body_text, status)
     values ('bbbbbbbb-0000-0000-0000-000000000001',
             'aaaaaaaa-0000-0000-0000-000000000001',
             '11111111-0000-0000-0000-000000000001', 't1member@t.example',
             'Hi', 'x', 'bogus')$$,
  '23514', null, 'outbox status is constrained to the lifecycle');

select throws_ok(
  $$insert into notifications.notification_template
     (tenant_id, name, template_key, subject, body_text)
     values ('bbbbbbbb-0000-0000-0000-000000000001', 'NT-DUP', 'dup', 'Hi', 'x'),
           ('bbbbbbbb-0000-0000-0000-000000000001', 'NT-DUP2', 'dup', 'Hi', 'x')$$,
  '23505', null, 'template keys are unique per tenant');

select throws_ok(
  $$select message from queue.q_default$$,
  '42501', null, 'engine cannot read queued payloads');
select is(
  (select notifications.recipient_email('bbbbbbbb-0000-0000-0000-000000000001',
                               '11111111-0000-0000-0000-000000000001')),
  't1member@t.example', 'the lookup answers for a member');
select is(
  (select notifications.recipient_email('bbbbbbbb-0000-0000-0000-000000000002',
                               '11111111-0000-0000-0000-000000000001')),
  null, 'the lookup stays silent cross-tenant');
select is(
  (select notifications.recipient_email('bbbbbbbb-0000-0000-0000-000000000001',
                               '11111111-0000-0000-0000-000000000002')),
  null, 'the lookup stays silent for a non-member');

select lives_ok(
  $$insert into notifications.notification_email
     (id, tenant_id, notification_id, to_user_id, to_email, subject, body_text)
     values ('cccccccc-0000-0000-0000-000000000001',
             'bbbbbbbb-0000-0000-0000-000000000001',
             'aaaaaaaa-0000-0000-0000-000000000001',
             '11111111-0000-0000-0000-000000000001', 't1member@t.example',
             'Hi', 'hello')$$,
  'an outbox row links to its inbox row');
select lives_ok(
  $$delete from notifications.notification
     where id = 'aaaaaaaa-0000-0000-0000-000000000001'$$,
  'deleting the inbox row is allowed');
select is(
  (select notification_id from notifications.notification_email
    where id = 'cccccccc-0000-0000-0000-000000000001'),
  null, 'deleting the inbox row unlinks (never cascades) the email');

reset role;

rollback;
