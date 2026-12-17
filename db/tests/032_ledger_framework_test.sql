-- pgTAP: ledger helper (ARCHITECTURE.md §20; issues #46, #358).
--
-- `core.apply_ledger_standards` wires an entity table as a ledger: the
-- tenant key (no RLS) and the service-managed posting-link columns.
-- Ledger rows are append-only through a kernel write hook in Python
-- (`erp_core.kernel.document_guards`, tested in
-- `packages/erp-core/tests/test_document_guards.py`), not a trigger.
-- Run with `erp db test`.
begin;
select plan(9);

-- The helper exists and stays out of client hands.
select has_function('core', 'apply_ledger_standards', '{text, text}',
  'ledger standards helper exists');
select ok(
  not has_function_privilege('public', 'core.apply_ledger_standards(text, text)', 'execute'),
  'public cannot execute the ledger standards helper');
select hasnt_function('core', 'enforce_ledger_immutable',
  'the append-only rule is no database function');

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

select hasnt_trigger('t32', 'movement', 'ledger_immutable',
  'ledger table carries no ledger trigger');
select hasnt_trigger('t32', 'movement', 'lifecycle_immutable',
  'ledger table carries no lifecycle trigger');
select has_column('t32', 'movement', 'source_entity', 'ledger table has source_entity');
select has_column('t32', 'movement', 'source_id', 'ledger table has source_id');
select has_column('t32', 'movement', 'reversal_of', 'ledger table has reversal_of');
select has_column('t32', 'movement', 'is_reversal', 'ledger table has is_reversal');

select * from finish();
rollback;
