-- pgTAP: migration 0021 fans ``meta_changed`` out from every compilation input.
-- Run with `supabase test db` (rollback at the end keeps the shared DB clean).
begin;
select plan(11);

-- The trigger function exists exactly once.
select is(
  (select count(*)::int from pg_proc p
    join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'meta' and p.proname = 'notify_meta_changed'),
  1, 'meta.notify_meta_changed() exists'
);

-- One trigger per compilation input table (issue #15 scope list).
select has_trigger('meta', 'entity', 'trg_entity_meta_changed', 'entity fans out');
select has_trigger('meta', 'field', 'trg_field_meta_changed', 'field fans out');
select has_trigger('meta', 'view', 'trg_view_meta_changed', 'view fans out');
select has_trigger('meta', 'patch', 'trg_patch_meta_changed', 'patch fans out');
select has_trigger('meta', 'permission', 'trg_permission_meta_changed', 'permission fans out');
select has_trigger('meta', 'record_rule', 'trg_record_rule_meta_changed', 'record_rule fans out');
select has_trigger('meta', 'customization', 'trg_customization_meta_changed', 'customization fans out');
select has_trigger('meta', 'tenant_module', 'trg_tenant_module_meta_changed', 'tenant_module fans out');
select has_trigger('meta', 'installed_module', 'trg_installed_module_meta_changed', 'installed_module fans out');

-- Smoke: a write+delete cycle fires the function without error (delivery
-- itself is proven by the compiler cross-process tests, pgTAP cannot LISTEN).
insert into meta.entity (key, module, table_name, label, definition)
  values ('tap.Scratch', 'tap', 'tap.scratch', 'Scratch', '{}');
delete from meta.entity where key = 'tap.Scratch';
select pass('entity write cycle fires the trigger cleanly');

select * from finish();
rollback;
