-- Core cannot be disabled, only removed with its tenant (issue #83).
-- Forward-only (never edit 0001–0025).
--
-- Migration 0025 guarded both UPDATE and DELETE of the ``core`` row in
-- ``meta.tenant_module``. The DELETE guard was wrong: it fired on the
-- ``core.tenant`` cascade too, making tenants impossible to delete, and
-- broke the standard test teardown (``DELETE FROM meta.tenant_module
-- WHERE tenant_id = ...``). This migration narrows the backstop to what
-- is actually invariant: a tenant's ``core`` row can never flip away from
-- ``enabled``. Removing the row stays possible — deleting a tenant drops
-- its flags with it, and a stray single-row delete is repaired by
-- re-enabling, which is an upsert. Application layers refuse the disable
-- first (``plan_disable`` in ``erp_core.modules.activation``, the CLI,
-- and the API), so the trigger only catches stray SQL.
set lock_timeout = '5s';

create or replace function meta.prevent_core_disable()
returns trigger
language plpgsql
as $$
begin
  if TG_OP = 'DELETE' then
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
  ' UPDATE that would flip a tenant''s ``core`` row away from ``enabled''.'
  ' DELETE stays allowed so tenant deletion (which cascades to'
  ' ``meta.tenant_module``) and flag cleanup keep working; re-enabling'
  ' ``core`` is an upsert that repairs a stray row delete.';
