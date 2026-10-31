-- pgTAP: migration 0022 orphan flags on meta.customization (§8, issue #16).
-- Columns, partial index, unchanged RLS/grants, and the flag lifecycle.
-- Run with `supabase test db` (rollback at the end keeps the shared DB clean).
begin;
select plan(12);

-- Orphan columns exist with the right shape.
select has_column('meta', 'customization', 'is_orphaned', 'customization has is_orphaned');
select has_column('meta', 'customization', 'orphan_reason', 'customization has orphan_reason');
select has_column('meta', 'customization', 'orphaned_at', 'customization has orphaned_at');
select is(
  (select column_default from information_schema.columns
    where table_schema = 'meta' and table_name = 'customization'
      and column_name = 'is_orphaned'),
  'false', 'is_orphaned defaults to false');
select has_index('meta', 'customization', 'ix_customization_orphaned',
  'partial orphan index exists');

-- RLS and grants are unchanged from 0006: forced isolation, engine-only.
select is(
  (select count(*)::int from pg_class c
     join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'meta' and c.relname = 'customization'
      and c.relrowsecurity and c.relforcerowsecurity),
  1, 'RLS is still enabled and forced on customization');
select policies_are('meta', 'customization', array['tenant_isolation'],
  'customization is still tenant-scoped');
select table_privs_are('meta', 'customization', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine still has full DML on customization');
select is_empty(
  $$select 1 from information_schema.role_table_grants
    where table_schema = 'meta' and table_name = 'customization'
      and grantee in ('anon', 'authenticated')$$,
  'anon and authenticated still have no grants on customization');

-- Flag lifecycle: rows land live, flag on with a reason, clear cleanly.
insert into core.tenant (id, name, slug) values
  ('c3c3c3c3-3333-3333-3333-333333333333', 'Orphan A', 'orphan-a');
insert into meta.customization (tenant_id, target, kind, payload) values
  ('c3c3c3c3-3333-3333-3333-333333333333', 'core.Company', 'property_override',
   '{"field": "company_name", "property": "required", "value": true}');
select is(
  (select is_orphaned from meta.customization
    where tenant_id = 'c3c3c3c3-3333-3333-3333-333333333333'),
  false, 'new customizations land live');
update meta.customization
   set is_orphaned = true,
       orphan_reason = 'field ''gone'' no longer exists on ''core.Company''',
       orphaned_at = now(),
       updated_at = now()
 where tenant_id = 'c3c3c3c3-3333-3333-3333-333333333333';
select is(
  (select orphan_reason from meta.customization
    where tenant_id = 'c3c3c3c3-3333-3333-3333-333333333333'),
  'field ''gone'' no longer exists on ''core.Company''',
  'orphan reason round-trips');
update meta.customization
   set is_orphaned = false, orphan_reason = null, orphaned_at = null
 where tenant_id = 'c3c3c3c3-3333-3333-3333-333333333333';
select is(
  (select count(*)::int from meta.customization
    where tenant_id = 'c3c3c3c3-3333-3333-3333-333333333333' and not is_orphaned),
  1, 'clearing the flag revives the row');

select * from finish();
rollback;
