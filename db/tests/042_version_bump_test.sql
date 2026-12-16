-- pgTAP: version moves on every content change (issue #274, round 5).
--
-- The document `version` is the ETag and the If-Match guard (§11, §12), so
-- ANY content change must bump it — including raw-SQL module updates that
-- never touch the write path (receipts completing orders, deliveries
-- completing orders). `core.bump_version_on_change()` is the platform
-- guarantee: a BEFORE UPDATE trigger on every entity table that bumps
-- `version` (and stamps `modified_at`) whenever the row's content changed
-- and the statement did not bump the version itself.
--
-- Contract, on scratch tables (rolled back): explicit bumps are respected
-- (never doubled), bookkeeping-only and no-op writes leave the version,
-- child rows bump like parents, ledger entry tables stay exempt.
-- Run with `erp db test`.
begin;
select plan(15);

-- The helper exists and stays out of client hands.
select has_function('core', 'bump_version_on_change', '{}',
  'version bump function exists');
select ok(
  not has_function_privilege('public', 'core.bump_version_on_change()', 'execute'),
  'public cannot execute the version bump function');

-- Scratch tables (rolled back): a parent and a child, wired exactly like
-- module tables through `core.create_entity_table`.
create schema t42;
select core.create_entity_table('t42', 'doc', false);
alter table t42.doc add column title text;
select core.create_entity_table('t42', 'entry', false);
select core.create_entity_table('t42', 'line', true);
alter table t42.line add column label text;

select has_trigger('t42', 'doc', 'bump_version',
  'parent table carries the bump_version trigger');
select has_trigger('t42', 'line', 'bump_version',
  'child table carries the bump_version trigger');

-- Ledger entry tables are exempt: append-only rows never legally update.
-- A scratch table wired through `core.apply_ledger_standards` keeps only
-- the immutability guard (a platform file must not depend on module tables).
select core.apply_ledger_standards('t42', 'entry');
select is(
  (select count(*)::int from pg_trigger
    where tgrelid = 't42.entry'::regclass
      and tgname = 'bump_version' and not tgisinternal),
  0,
  'ledger entry table carries no bump_version trigger');

-- An existing platform table carries the backfilled trigger.
select has_trigger('core', 'company', 'bump_version',
  'backfilled trigger on core.company');
-- Tables created by migrations are covered on a FRESH install too, where
-- meta.entity is still empty while migrations run (0057): no entity table
-- of the kernel schema is left without the trigger.
select has_trigger('core', 'comment', 'bump_version',
  'backfilled trigger on core.comment');
select is(
  (select count(*)::int
     from pg_class c join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'core' and c.relkind = 'r' and not c.relispartition
      and exists (select 1 from pg_class i
                   where i.relnamespace = c.relnamespace and i.relkind = 'i'
                     and i.relname = 'ix_' || c.relname || '_tenant_id')
      and exists (select 1 from pg_attribute a
                   where a.attrelid = c.oid and a.attname = 'version' and not a.attisdropped)
      and not exists (select 1 from pg_trigger g
                       where g.tgrelid = c.oid and g.tgname in ('bump_version', 'ledger_immutable')
                         and not g.tgisinternal)),
  0,
  'no kernel entity table is left without the bump_version trigger');

insert into t42.doc (tenant_id, name, title, modified_at)
  values ('42424242-4242-4242-4242-424242424242', 'T42-00001', 'alpha',
          '2000-01-01T00:00:00+00:00');

-- A raw-SQL content change without a version bump moves version exactly
-- once and stamps modified_at: this is the receipt-completes-order path.
update t42.doc set title = 'beta'
  where tenant_id = '42424242-4242-4242-4242-424242424242';
select is(
  (select version from t42.doc where tenant_id = '42424242-4242-4242-4242-424242424242'),
  2,
  'raw content update bumps version exactly once');
select ok(
  (select modified_at from t42.doc where tenant_id = '42424242-4242-4242-4242-424242424242')
    > '2000-01-01T00:00:00+00:00',
  'raw content update stamps modified_at');

-- Callers that bump the version themselves own the number: no double bump.
update t42.doc set title = 'gamma', version = version + 1
  where tenant_id = '42424242-4242-4242-4242-424242424242';
select is(
  (select version from t42.doc where tenant_id = '42424242-4242-4242-4242-424242424242'),
  3,
  'explicit version bump is respected, never doubled');

-- A no-op write and a bookkeeping-only touch leave the version stable, so
-- ETags stay valid and caches are never invalidated for nothing.
update t42.doc set title = 'gamma'
  where tenant_id = '42424242-4242-4242-4242-424242424242';
select is(
  (select version from t42.doc where tenant_id = '42424242-4242-4242-4242-424242424242'),
  3,
  'no-op update leaves the version');
update t42.doc set modified_at = now()
  where tenant_id = '42424242-4242-4242-4242-424242424242';
select is(
  (select version from t42.doc where tenant_id = '42424242-4242-4242-4242-424242424242'),
  3,
  'bookkeeping-only touch leaves the version');

-- Custom payload changes are content changes too.
update t42.doc set custom = '{"k": "v"}'
  where tenant_id = '42424242-4242-4242-4242-424242424242';
select is(
  (select version from t42.doc where tenant_id = '42424242-4242-4242-4242-424242424242'),
  4,
  'custom payload change bumps the version');

-- Child rows bump like parents (server-recomputed line amounts move them).
insert into t42.line (tenant_id, parent_id, parent_field, idx, label)
  values ('42424242-4242-4242-4242-424242424242',
          '00000000-0000-0000-0000-000000000000', 'lines', 0, 'first');
update t42.line set label = 'second'
  where tenant_id = '42424242-4242-4242-4242-424242424242';
select is(
  (select version from t42.line where tenant_id = '42424242-4242-4242-4242-424242424242'),
  2,
  'raw child update bumps the child version exactly once');

rollback;
