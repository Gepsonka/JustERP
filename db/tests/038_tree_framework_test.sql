-- pgTAP: tree entity index (ARCHITECTURE.md §7; issues #263, #358).
--
-- `core.apply_tree_standards` adds the `(tenant_id, parent)` index the
-- tree walks need; `core.drop_tree_standards` removes it. The tree rule
-- (a live parent of the same tenant, no cycles, a depth cap) is a kernel
-- write hook in Python (`erp_core.kernel.document_guards`, tested in
-- `packages/erp-core/tests/test_document_guards.py`), not a trigger.
-- Run with `erp db test`.
begin;
select plan(12);

-- Helpers exist and stay out of client hands; the rule is no function.
select has_function('core', 'apply_tree_standards', '{text, text, text, integer}',
  'tree standards helper exists');
select has_function('core', 'drop_tree_standards', '{text, text}',
  'tree drop helper exists');
select hasnt_function('core', 'enforce_tree_integrity',
  'the tree rule is no database function');
select ok(
  not has_function_privilege('public', 'core.apply_tree_standards(text, text, text, integer)', 'execute'),
  'public cannot execute the tree standards helper');
select ok(
  not has_function_privilege('public', 'core.drop_tree_standards(text, text)', 'execute'),
  'public cannot execute the tree drop helper');

-- Scratch tree table (rolled back): neutral nodes, never a business
-- entity. Mirrors what the metadata sync wires for `tree` entities.
create schema t38;
select core.create_entity_table('t38', 'node', false);
alter table t38.node add column parent uuid;
select core.apply_tree_standards('t38', 'node', 'parent', 3);

select hasnt_trigger('t38', 'node', 'tree_integrity',
  'tree table carries no tree trigger');
select has_index('t38', 'node', 'ix_node_parent',
  'tree table has the (tenant_id, parent) index');
select is(
  (select indexdef from pg_indexes
    where schemaname = 't38' and tablename = 'node' and indexname = 'ix_node_parent'),
  'CREATE INDEX ix_node_parent ON t38.node USING btree (tenant_id, parent)',
  'tree index leads with tenant_id on the parent column');

-- Bad wiring fails fast.
select throws_ok(
  $$select core.apply_tree_standards('t38', 'node', 'name', 3)$$,
  'P0001', null, 'a non-uuid parent column is refused');
select throws_ok(
  $$select core.apply_tree_standards('t38', 'node', 'parent', 0)$$,
  'P0001', null, 'a max depth below 1 is refused');

-- Unwiring drops the index again.
select core.drop_tree_standards('t38', 'node');
select hasnt_index('t38', 'node', 'ix_node_parent', 'the drop helper removes the index');
select has_table('t38', 'node', 'the table itself stays');

select * from finish();
rollback;
