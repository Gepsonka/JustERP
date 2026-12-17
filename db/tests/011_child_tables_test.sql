-- pgTAP: child entity tables (ARCHITECTURE.md §6.2, §11; issues #24, #358).
--
-- Child rows change only while their parent document is a draft: that
-- rule is a kernel write hook in Python (`erp_core.kernel.document_guards`,
-- tested in `packages/erp-core/tests/test_document_guards.py`). Postgres
-- keeps the child linkage columns and index, and no trigger or function.
-- Run with `erp db test`.
begin;
select plan(6);

create schema if not exists tst;
select core.create_entity_table('tst', 'kid_order', false);
select core.create_entity_table('tst', 'kid_order_item', true);
select core.apply_entity_standards('tst', 'kid_order_item', true);

select has_column('tst', 'kid_order_item', 'parent_id', 'child table has parent_id');
select has_column('tst', 'kid_order_item', 'parent_field', 'child table has parent_field');
select has_index('tst', 'kid_order_item', 'ix_kid_order_item_parent',
  'child table has its (parent_id, parent_field, idx) index');
select hasnt_function('core', 'enforce_child_parent_lifecycle',
  'the child lifecycle rule is no database function');
select hasnt_trigger('tst', 'kid_order_item', 'child_lifecycle_immutable',
  'child table carries no child lifecycle trigger');
select hasnt_trigger('tst', 'kid_order', 'lifecycle_immutable',
  'parent table carries no lifecycle trigger');

select * from finish();
rollback;
