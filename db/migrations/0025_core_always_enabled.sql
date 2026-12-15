-- Core is always enabled (issue #83, ARCHITECTURE.md §9.7).
-- Forward-only (never edit 0001–0024).
--
-- ``plan_enable`` in ``erp_core.modules.activation`` always selects
-- ``core`` and ``plan_disable`` refuses it, but nothing stopped a stray
-- ``UPDATE``/``DELETE`` on ``meta.tenant_module`` from disabling the one
-- module every tenant needs. This trigger is the database backstop: the
-- ``core`` row for a tenant can be inserted enabled and left alone, never
-- switched off or removed. Disabling any other module keeps its data (the
-- row flips to ``disabled``), so re-enabling restores it losslessly.
set lock_timeout = '5s';

create or replace function meta.prevent_core_disable()
returns trigger
language plpgsql
as $$
begin
  if TG_OP = 'DELETE' then
    if OLD.module = 'core' then
      raise exception 'core module is always enabled and cannot be removed';
    end if;
    return OLD;
  end if;
  if NEW.module = 'core' and NEW.state <> 'enabled' then
    raise exception 'core module is always enabled and cannot be disabled';
  end if;
  return NEW;
end;
$$;

comment on function meta.prevent_core_disable() is
  'Backstop for the always-enabled ``core`` module (issue #83): refuse any'
  ' UPDATE that would flip a tenant''s ``core`` row away from ``enabled'''
  ' or any DELETE of that row. Other modules disable freely (data kept).';

drop trigger if exists trg_tenant_module_core_always_enabled on meta.tenant_module;
create trigger trg_tenant_module_core_always_enabled
  before update or delete on meta.tenant_module
  for each row execute function meta.prevent_core_disable();
