-- pgTAP: document lifecycle storage (ARCHITECTURE.md §11, §19; issues #23, #358).
--
-- The lifecycle rules (drafts editable, submitted documents limited to
-- `allow_on_submit` fields and lifecycle moves, cancelled ones frozen,
-- deletes draft-only) are kernel write hooks in Python
-- (`erp_core.kernel.document_guards`, tested in
-- `packages/erp-core/tests/test_document_guards.py`). Postgres keeps the
-- flag they read and no trigger or function of its own. Run with
-- `erp db test`.
begin;
select plan(4);

select has_column('meta', 'field', 'allow_on_submit', 'meta.field has allow_on_submit');
select hasnt_function('core', 'enforce_lifecycle_immutable',
  'the lifecycle rule is no database function');
select hasnt_trigger('crm', 'customer', 'lifecycle_immutable',
  'crm.customer carries no lifecycle trigger');
select hasnt_trigger('core', 'company', 'lifecycle_immutable',
  'core.company carries no lifecycle trigger');

select * from finish();
rollback;
