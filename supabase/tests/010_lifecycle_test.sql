-- pgTAP: document lifecycle immutability (ARCHITECTURE.md §11, §19; issue #23).
--
-- The `lifecycle_immutable` trigger on every parent entity table is the
-- database backstop behind the API lifecycle actions: drafts (docstatus 0)
-- stay fully editable, submitted documents (1) accept only docstatus
-- transitions, bookkeeping, and `allow_on_submit` fields, and cancelled
-- documents (2) are frozen except for the soft-delete stamp. Deletes are
-- draft-only. Run with `supabase test db`.
begin;
select plan(21);

-- Catalog: the flag the trigger and the API read.
select has_column('meta', 'field', 'allow_on_submit', 'meta.field has allow_on_submit');

-- Guard function and trigger wiring.
select has_function('core', 'enforce_lifecycle_immutable', '{}',
  'lifecycle guard function exists');
select has_trigger('crm', 'customer', 'lifecycle_immutable',
  'crm.customer carries the lifecycle trigger');
select has_trigger('core', 'company', 'lifecycle_immutable',
  'core.company carries the lifecycle trigger');
select ok(
  not has_function_privilege('anon', 'core.enforce_lifecycle_immutable()', 'execute'),
  'anon cannot execute the lifecycle guard');

-- Mark `phone` editable-after-submit for this tenant fixture (rolled back).
update meta.field set allow_on_submit = true
  where entity_key = 'crm.Customer' and fieldname = 'phone';

-- RLS as the engine role, like the API path.
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', '00000000-0000-0000-0000-0000000000c1', true);
select set_config('app.user_id', '00000000-0000-0000-0000-0000000000c2', true);

insert into crm.customer (tenant_id, name, customer_name)
  values ('00000000-0000-0000-0000-0000000000c1', 'CUST-LC1', 'Lifecycle One');
select is(
  (select docstatus from crm.customer where name = 'CUST-LC1')::int, 0,
  'new documents are drafts');

-- Drafts stay fully editable, including the submit transition.
update crm.customer set customer_name = 'Lifecycle One (draft)' where name = 'CUST-LC1';
select is(
  (select customer_name from crm.customer where name = 'CUST-LC1'),
  'Lifecycle One (draft)', 'draft fields stay editable');
update crm.customer set docstatus = 1 where name = 'CUST-LC1';
select is(
  (select docstatus from crm.customer where name = 'CUST-LC1')::int, 1,
  'draft submits to docstatus 1');

-- Submitted documents reject ordinary edits and backward transitions.
select throws_ok(
  $$update crm.customer set customer_name = 'Hacked' where name = 'CUST-LC1'$$,
  'P0001'::char(5), null::text, 'submitted: plain field update is rejected');
select throws_ok(
  $$update crm.customer set custom = '{"tier": "gold"}' where name = 'CUST-LC1'$$,
  'P0001'::char(5), null::text, 'submitted: custom payload update is rejected');
select throws_ok(
  $$update crm.customer set docstatus = 0 where name = 'CUST-LC1'$$,
  'P0001'::char(5), null::text, 'submitted: return to draft is rejected');
select throws_ok(
  $$delete from crm.customer where name = 'CUST-LC1'$$,
  'P0001'::char(5), null::text, 'submitted: hard delete is rejected');

-- ... but allow_on_submit fields stay writable while submitted.
update crm.customer set phone = '+31-20-1234567' where name = 'CUST-LC1';
select is(
  (select phone from crm.customer where name = 'CUST-LC1'), '+31-20-1234567',
  'submitted: allow_on_submit field stays writable');

-- Cancel moves 1 -> 2 and touches lifecycle state only.
select throws_ok(
  $$update crm.customer set docstatus = 2, phone = '+31-20-0000000' where name = 'CUST-LC1'$$,
  'P0001'::char(5), null::text, 'cancel cannot smuggle a data change');
update crm.customer set docstatus = 2 where name = 'CUST-LC1';
select is(
  (select docstatus from crm.customer where name = 'CUST-LC1')::int, 2,
  'submitted document cancels to docstatus 2');

-- Cancelled documents are read-only except the soft-delete stamp.
select throws_ok(
  $$update crm.customer set phone = '+31-20-9999999' where name = 'CUST-LC1'$$,
  'P0001'::char(5), null::text, 'cancelled: allow_on_submit field is frozen');
select throws_ok(
  $$update crm.customer set docstatus = 0 where name = 'CUST-LC1'$$,
  'P0001'::char(5), null::text, 'cancelled: return to draft is rejected');
select throws_ok(
  $$update crm.customer set docstatus = 1 where name = 'CUST-LC1'$$,
  'P0001'::char(5), null::text, 'cancelled: resubmit is rejected');
update crm.customer set deleted_at = now() where name = 'CUST-LC1';
select ok(
  (select deleted_at is not null from crm.customer where name = 'CUST-LC1'),
  'cancelled: soft-delete stamp is allowed');
select throws_ok(
  $$delete from crm.customer where name = 'CUST-LC1'$$,
  'P0001'::char(5), null::text, 'cancelled: hard delete is rejected');

-- Drafts delete outright.
insert into crm.customer (tenant_id, name, customer_name)
  values ('00000000-0000-0000-0000-0000000000c1', 'CUST-LC2', 'Lifecycle Two');
delete from crm.customer where name = 'CUST-LC2';
select is(
  (select count(*)::int from crm.customer where name = 'CUST-LC2'), 0,
  'draft: hard delete removes the row');

reset role;
select * from finish();
rollback;
