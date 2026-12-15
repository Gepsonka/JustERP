-- pgTAP: tree entity guard (ARCHITECTURE.md §7; issue #263).
--
-- `core.apply_tree_standards` wires an entity table as a tree: a
-- `(tenant_id, parent)` index plus the `tree_integrity` trigger that
-- rejects, in the same transaction, a parent from another tenant (or a
-- missing/deleted parent), a parent equal to the row itself, a cycle,
-- and a depth beyond the limit. Inserts of roots and plain column
-- updates stay open. Run with `erp db test`.
begin;
select plan(19);

-- Guard function and helpers exist, and stay out of client hands.
select has_function('core', 'enforce_tree_integrity', '{}',
  'tree guard function exists');
select has_function('core', 'apply_tree_standards', '{text, text, text, integer}',
  'tree standards helper exists');
select has_function('core', 'drop_tree_standards', '{text, text}',
  'tree drop helper exists');
select ok(
  not has_function_privilege('public', 'core.enforce_tree_integrity()', 'execute'),
  'public cannot execute the tree guard');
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

select has_trigger('t38', 'node', 'tree_integrity',
  'tree table carries the tree_integrity trigger');
select has_index('t38', 'node', 'ix_node_parent',
  'tree table has the (tenant_id, parent) index');
select is(
  (select indexdef from pg_indexes
    where schemaname = 't38' and tablename = 'node' and indexname = 'ix_node_parent'),
  'CREATE INDEX ix_node_parent ON t38.node USING btree (tenant_id, parent)',
  'tree index leads with tenant_id on the parent column');

-- Bad wiring fails fast instead of installing a broken trigger.
select throws_ok(
  $$select core.apply_tree_standards('t38', 'node', 'name', 3)$$,
  'P0001', null, 'a non-uuid parent column is refused');
select throws_ok(
  $$select core.apply_tree_standards('t38', 'node', 'parent', 0)$$,
  'P0001', null, 'a max depth below 1 is refused');

-- RLS as the engine role, like the API path.
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', '00000000-0000-0000-0000-00000000003c', true);
select set_config('app.user_id', '00000000-0000-0000-0000-00000000003d', true);

-- Roots and children insert; bumping an unrelated column stays open.
insert into t38.node (id, tenant_id, name, parent)
  values ('aaaaaaaa-0000-0000-0000-000000000001', '00000000-0000-0000-0000-00000000003c',
    'T37-ROOT', null);
insert into t38.node (id, tenant_id, name, parent)
  values ('aaaaaaaa-0000-0000-0000-000000000002', '00000000-0000-0000-0000-00000000003c',
    'T37-A', 'aaaaaaaa-0000-0000-0000-000000000001');
select is(
  (select count(*)::int from t38.node
    where tenant_id = '00000000-0000-0000-0000-00000000003c'), 2,
  'engine role can insert roots and children');
update t38.node set name = 'T37-A2'
  where id = 'aaaaaaaa-0000-0000-0000-000000000002';
select is(
  (select name from t38.node where id = 'aaaaaaaa-0000-0000-0000-000000000002'),
  'T37-A2', 'updating a non-parent column stays open');

-- Self parent, missing parent and foreign-tenant parent are refused.
select throws_ok(
  $$insert into t38.node (id, tenant_id, name, parent)
      values ('aaaaaaaa-0000-0000-0000-000000000009', '00000000-0000-0000-0000-00000000003c',
        'T37-SELF', 'aaaaaaaa-0000-0000-0000-000000000009')$$,
  'P0001', null, 'a node cannot be its own parent');
select throws_ok(
  $$insert into t38.node (id, tenant_id, name, parent)
      values ('aaaaaaaa-0000-0000-0000-000000000009', '00000000-0000-0000-0000-00000000003c',
        'T37-GHOST', 'aaaaaaaa-0000-0000-0000-0000000000ff')$$,
  'P0001', null, 'a missing parent is refused');
select throws_ok(
  $$insert into t38.node (id, tenant_id, name, parent)
      values ('bbbbbbbb-0000-0000-0000-000000000001', 'bbbbbbbb-0000-0000-0000-000000000002',
        'T37-X', 'aaaaaaaa-0000-0000-0000-000000000001')$$,
  'P0001', null, 'a parent from another tenant is refused');

-- A cycle through a move is refused: B sits below A, so A cannot move below B.
insert into t38.node (id, tenant_id, name, parent)
  values ('aaaaaaaa-0000-0000-0000-000000000003', '00000000-0000-0000-0000-00000000003c',
    'T37-B', 'aaaaaaaa-0000-0000-0000-000000000002');
select throws_ok(
  $$update t38.node set parent = 'aaaaaaaa-0000-0000-0000-000000000003'
      where id = 'aaaaaaaa-0000-0000-0000-000000000002'$$,
  'P0001', null, 'moving A below its own descendant B is refused as a cycle');

-- Depth beyond the limit (3) is refused: root/A/B already fill it.
-- Moving B back to the root is open.
select throws_ok(
  $$insert into t38.node (id, tenant_id, name, parent)
      values ('aaaaaaaa-0000-0000-0000-000000000004', '00000000-0000-0000-0000-00000000003c',
        'T37-DEEP', 'aaaaaaaa-0000-0000-0000-000000000003')$$,
  'P0001', null, 'a fourth level past max_depth 3 is refused');
update t38.node set parent = null
  where id = 'aaaaaaaa-0000-0000-0000-000000000003';
select is(
  (select parent from t38.node where id = 'aaaaaaaa-0000-0000-0000-000000000003'),
  null, 'moving a node back to the root stays open');

select * from finish();
rollback;
