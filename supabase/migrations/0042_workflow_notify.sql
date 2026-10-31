-- 0042: repair ``meta.notify_meta_changed()`` (issue #44).
--
-- Migration 0041 replaced the 0021 trigger function with a simplified one
-- (different payload shape, no tenant scoping). This restores the 0021
-- definition verbatim and adds the ``workflow`` branch, so
-- ``meta.workflow`` writes fan out through the same ``meta_changed``
-- channel the compiler cache listens on. Forward-only: 0041 already
-- applied on existing stacks.
--
-- Roll back by hand (needs a migration owner session):
--   DROP TRIGGER trg_workflow_meta_changed ON meta.workflow;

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
  elsif TG_TABLE_NAME in ('field', 'view', 'permission', 'record_rule', 'workflow') then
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

drop trigger if exists trg_workflow_meta_changed on meta.workflow;
create trigger trg_workflow_meta_changed
  after insert or update or delete on meta.workflow
  for each row execute function meta.notify_meta_changed();

revoke all on function meta.notify_meta_changed() from public, anon, authenticated;
grant execute on function meta.notify_meta_changed() to erp_engine;
