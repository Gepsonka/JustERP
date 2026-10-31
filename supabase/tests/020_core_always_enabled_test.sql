-- pgTAP: core is always enabled (migrations 0025–0026, issue #83).
-- The ``core`` row in ``meta.tenant_module`` can never flip to
-- ``disabled``; every other module disables freely and keeps its data.
-- DELETE stays allowed so tenant deletion (which cascades) and flag
-- cleanup keep working. Uses a throwaway tenant; rolled back at the end
-- so the shared database stays clean.
begin;
select plan(7);

insert into core.tenant (id, name, slug) values
  ('c0c0c0c0-0000-4000-8000-000000000083', 'Core Guard', 'core-guard-83');
insert into meta.tenant_module (tenant_id, module, state) values
  ('c0c0c0c0-0000-4000-8000-000000000083', 'core', 'enabled'),
  ('c0c0c0c0-0000-4000-8000-000000000083', 'sales', 'enabled');

select throws_ok(
  $$update meta.tenant_module set state = 'disabled'
     where tenant_id = 'c0c0c0c0-0000-4000-8000-000000000083' and module = 'core'$$,
  'P0001', 'core module is always enabled and cannot be disabled',
  'disabling core is refused');

select lives_ok(
  $$update meta.tenant_module set state = 'disabled'
     where tenant_id = 'c0c0c0c0-0000-4000-8000-000000000083' and module = 'sales'$$,
  'disabling a non-core module still works');

select is(
  (select state from meta.tenant_module
    where tenant_id = 'c0c0c0c0-0000-4000-8000-000000000083' and module = 'sales'),
  'disabled', 'the sales row flips to disabled (data kept)');

select lives_ok(
  $$update meta.tenant_module set state = 'enabled'
     where tenant_id = 'c0c0c0c0-0000-4000-8000-000000000083' and module = 'sales'$$,
  're-enabling restores the module');

select lives_ok(
  $$delete from meta.tenant_module
     where tenant_id = 'c0c0c0c0-0000-4000-8000-000000000083' and module = 'sales'$$,
  'deleting a non-core row is allowed (flag cleanup keeps working)');

select is(
  (select state from meta.tenant_module
    where tenant_id = 'c0c0c0c0-0000-4000-8000-000000000083' and module = 'core'),
  'enabled', 'the core row is still enabled');

select has_trigger('meta', 'tenant_module', 'trg_tenant_module_core_always_enabled',
  'core-always-enabled trigger exists on tenant_module');

select * from finish();
rollback;
