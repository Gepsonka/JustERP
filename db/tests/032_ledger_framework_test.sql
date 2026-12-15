-- pgTAP: ledger append-only helper (ARCHITECTURE.md §20; issue #46).
--
-- `core.apply_ledger_standards` wires an entity table as a ledger: forced
-- RLS with the tenant-isolation policy, the service-managed posting-link
-- columns, and the `ledger_immutable` trigger that rejects UPDATE and
-- DELETE for every role (engine included). Inserts stay open, and the
-- lifecycle trigger is gone (ledger rows have no docstatus lifecycle).
-- Run with `erp db test`.
begin;
select plan(16);

-- Guard function and helper exist, and stay out of client hands.
select has_function('core', 'enforce_ledger_immutable', '{}',
  'ledger guard function exists');
select has_function('core', 'apply_ledger_standards', '{text, text}',
  'ledger standards helper exists');
select ok(
  not has_function_privilege('public', 'core.enforce_ledger_immutable()', 'execute'),
  'public cannot execute the ledger guard');
select ok(
  not has_function_privilege('public', 'core.apply_ledger_standards(text, text)', 'execute'),
  'public cannot execute the ledger standards helper');

-- Scratch ledger table (rolled back): a neutral movement entry, never a
-- business entity. Mirrors what a module migration writes by hand.
create schema t32;
select core.create_entity_table('t32', 'movement', false);
alter table t32.movement
  add column region text,
  add column category text,
  add column qty numeric,
  add column amount numeric;
select core.apply_ledger_standards('t32', 'movement');

select has_trigger('t32', 'movement', 'ledger_immutable',
  'ledger table carries the ledger_immutable trigger');
select ok(
  not exists (
    select 1 from pg_trigger
    where tgname = 'lifecycle_immutable' and tgrelid = 't32.movement'::regclass
  ),
  'ledger table carries no lifecycle trigger');
select is(
  (select relforcerowsecurity from pg_class
     join pg_namespace on pg_namespace.oid = pg_class.relnamespace
    where pg_namespace.nspname = 't32' and pg_class.relname = 'movement'),
  true, 'ledger table has RLS forced');
select has_column('t32', 'movement', 'source_entity', 'ledger table has source_entity');
select has_column('t32', 'movement', 'source_id', 'ledger table has source_id');
select has_column('t32', 'movement', 'reversal_of', 'ledger table has reversal_of');
select has_column('t32', 'movement', 'is_reversal', 'ledger table has is_reversal');

-- RLS as the engine role, like the API and posting-service path.
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', '00000000-0000-0000-0000-00000000003c', true);
select set_config('app.user_id', '00000000-0000-0000-0000-00000000003d', true);

-- Inserts are the only write: posting works, updates and deletes do not.
insert into t32.movement (tenant_id, name, region, category, qty, amount,
    source_entity, source_id)
  values ('00000000-0000-0000-0000-00000000003c', 'LED-T32-1', 'north', 'a',
    5, 50, 't32.Source', '00000000-0000-0000-0000-00000000003e');
select is(
  (select count(*) from t32.movement
    where tenant_id = '00000000-0000-0000-0000-00000000003c')::int, 1,
  'engine role can insert ledger rows');
select throws_ok(
  $$update t32.movement set qty = 6 where name = 'LED-T32-1'$$,
  'P0001'::char(5), null::text, 'engine role cannot update ledger rows');
select throws_ok(
  $$delete from t32.movement where name = 'LED-T32-1'$$,
  'P0001'::char(5), null::text, 'engine role cannot delete ledger rows');

-- The table owner is refused too: the trigger fires regardless of role.
reset role;
select throws_ok(
  $$update t32.movement set qty = 6 where name = 'LED-T32-1'$$,
  'P0001'::char(5), null::text, 'owner cannot update ledger rows');
select throws_ok(
  $$delete from t32.movement where name = 'LED-T32-1'$$,
  'P0001'::char(5), null::text, 'owner cannot delete ledger rows');

select * from finish();
rollback;
