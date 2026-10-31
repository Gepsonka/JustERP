-- 0021: fan out ``meta_changed`` from every metadata table that feeds compilation.
--
-- Why this file exists: the compiled-metadata cache (``ARCHITECTURE.md``
-- §7.5, issue #15) lives in every API replica and in the worker, keyed by
-- ``(tenant_id, entity_key, metadata_version, fingerprint)``. Until now the
-- only ``NOTIFY meta_changed`` came from ``sync_module_metadata`` (a bare
-- module name as payload, deploy-time only): tenant customization writes,
-- patch edits, permission changes and tenant-module toggles never fanned
-- out, so a second process kept serving the stale document until restart.
--
-- This adds one trigger function plus an AFTER INSERT OR UPDATE OR DELETE
-- trigger on each of the nine tables whose rows change compilation:
-- ``meta.entity``, ``meta.field``, ``meta.view``, ``meta.patch``,
-- ``meta.permission``, ``meta.record_rule``, ``meta.customization``,
-- ``meta.tenant_module`` and ``meta.installed_module``. Each firing sends
-- ``NOTIFY meta_changed`` with a JSON payload naming the scope:
-- ``{"tenant_id": <uuid or null>, "entity_key": <key or null>,
-- "module": <name or null>}``. ``pg_notify`` queues inside the writing
-- transaction and delivers on commit, so a rolled-back write never evicts.
--
-- Scope rules: global tables carry nulls (the listener evicts everything);
-- row tables carry their entity key; ``meta.customization`` carries its
-- tenant plus the entity key when the target names (or starts with) one;
-- ``meta.tenant_module`` carries its tenant with a null entity (module
-- enablement reshapes every entity's patch set). ``meta.metadata_version``
-- gets no trigger: ``sync_module_metadata`` already notifies there.
--
-- Roll back by hand (needs a migration owner session):
--   DROP TRIGGER trg_entity_meta_changed ON meta.entity;
--   ... (one per table, same names) ...
--   DROP FUNCTION meta.notify_meta_changed();

set lock_timeout = '5s';

create or replace function meta.notify_meta_changed()
returns trigger
language plpgsql
set search_path = ''
as $$
declare
  v_tenant text := null;
  v_entity text := null;
  v_module text := null;
  v_target text := null;
begin
  -- DELETE fires on the old row; every other op fires on the new row.
  if TG_TABLE_NAME = 'customization' then
    if TG_OP = 'DELETE' then
      v_tenant := (OLD.tenant_id)::text;
      v_target := OLD.target;
    else
      v_tenant := (NEW.tenant_id)::text;
      v_target := NEW.target;
    end if;
    -- The target names an entity (custom fields, overrides) or a view of
    -- one ("<entity>.form"); longest-prefix match resolves both, and a
    -- non-entity target (report, theme, ...) stays null-scoped to the
    -- tenant so nothing is wrongly kept.
    select key into v_entity from meta.entity
      where key = v_target or v_target like key || '.%'
      order by pg_catalog.length(key) desc limit 1;
  elsif TG_TABLE_NAME = 'tenant_module' then
    if TG_OP = 'DELETE' then
      v_tenant := (OLD.tenant_id)::text;
    else
      v_tenant := (NEW.tenant_id)::text;
    end if;
  elsif TG_TABLE_NAME = 'installed_module' then
    if TG_OP = 'DELETE' then
      v_module := OLD.name;
    else
      v_module := NEW.name;
    end if;
  elsif TG_TABLE_NAME = 'patch' then
    if TG_OP = 'DELETE' then
      v_target := OLD.target;
    else
      v_target := NEW.target;
    end if;
    select key into v_entity from meta.entity
      where key = v_target or v_target like key || '.%'
      order by pg_catalog.length(key) desc limit 1;
  elsif TG_TABLE_NAME = 'entity' then
    if TG_OP = 'DELETE' then
      v_entity := OLD.key;
    else
      v_entity := NEW.key;
    end if;
  elsif TG_TABLE_NAME in ('field', 'view', 'permission', 'record_rule') then
    if TG_OP = 'DELETE' then
      v_entity := OLD.entity_key;
    else
      v_entity := NEW.entity_key;
    end if;
  end if;

  perform pg_catalog.pg_notify(
    'meta_changed',
    jsonb_build_object(
      'tenant_id', v_tenant, 'entity_key', v_entity, 'module', v_module
    )::text
  );
  -- AFTER ROW triggers need a row value; the write itself is untouched.
  if TG_OP = 'DELETE' then
    return OLD;
  end if;
  return NEW;
end $$;

create trigger trg_entity_meta_changed
  after insert or update or delete on meta.entity
  for each row execute function meta.notify_meta_changed();

create trigger trg_field_meta_changed
  after insert or update or delete on meta.field
  for each row execute function meta.notify_meta_changed();

create trigger trg_view_meta_changed
  after insert or update or delete on meta.view
  for each row execute function meta.notify_meta_changed();

create trigger trg_patch_meta_changed
  after insert or update or delete on meta.patch
  for each row execute function meta.notify_meta_changed();

create trigger trg_permission_meta_changed
  after insert or update or delete on meta.permission
  for each row execute function meta.notify_meta_changed();

create trigger trg_record_rule_meta_changed
  after insert or update or delete on meta.record_rule
  for each row execute function meta.notify_meta_changed();

create trigger trg_customization_meta_changed
  after insert or update or delete on meta.customization
  for each row execute function meta.notify_meta_changed();

create trigger trg_tenant_module_meta_changed
  after insert or update or delete on meta.tenant_module
  for each row execute function meta.notify_meta_changed();

create trigger trg_installed_module_meta_changed
  after insert or update or delete on meta.installed_module
  for each row execute function meta.notify_meta_changed();
