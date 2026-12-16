-- pgTAP: version moves on every content change (issues #274, #358).
--
-- The document `version` is the ETag and the If-Match guard (§11, §12), so
-- ANY content change must bump it. That rule is a kernel write hook in
-- Python on every entity table (`erp_core.kernel.document_guards`, tested
-- in `packages/erp-core/tests/test_document_guards.py`). Postgres keeps
-- the column and no trigger or function: nothing in the database bumps a
-- version on its own. Run with `erp db test`.
begin;
select plan(3);

select hasnt_function('core', 'bump_version_on_change',
  'the version rule is no database function');
select has_column('core', 'company', 'version', 'entity tables keep their version column');
select is(
  (select count(*)::int from pg_trigger
    where not tgisinternal
      and tgname in ('bump_version', 'lifecycle_immutable', 'child_lifecycle_immutable',
                     'ledger_immutable', 'tree_integrity')),
  0,
  'no document lifecycle, ledger, version or tree trigger is left anywhere');

select * from finish();
rollback;
