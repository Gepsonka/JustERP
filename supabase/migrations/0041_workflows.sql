-- 0041: workflow engine storage (issue #44, ARCHITECTURE.md §16).
--
-- Module workflows sync into ``meta.workflow`` (one row per entity with a
-- workflow: the YAML file's normalized definition); tenant edits ride on
-- ``meta.customization`` rows of kind ``workflow``. SLA breach tracking
-- lives in ``core.workflow_sla_breach`` so the escalation job emits
-- ``workflow.sla_breached`` once per document and state (idempotent,
-- tenant-scoped). Forward-only.

set lock_timeout = '5s';

-- Module-owned workflow definitions, synced from metadata/workflows/*.yaml.
create table if not exists meta.workflow (
  entity_key text constraint pk_workflow primary key
    constraint fk_workflow_entity_key references meta.entity (key) on delete cascade,
  module text not null,
  name text not null,
  definition jsonb not null default '{}',
  is_active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index if not exists ix_workflow_module on meta.workflow (module);

alter table meta.workflow enable row level security;
alter table meta.workflow force row level security;
drop policy if exists engine_all on meta.workflow;
create policy engine_all on meta.workflow
  for all to erp_engine using (true) with check (true);
drop policy if exists deny_all on meta.workflow;
create policy deny_all on meta.workflow for all to public, anon, authenticated using (false);

-- One row per (tenant, entity, document, state) the SLA job has already
-- escalated: the job inserts before emitting, so a retry or a second
-- scheduler tick never double-emits (§16).
create table if not exists core.workflow_sla_breach (
  tenant_id uuid not null
    constraint fk_sla_breach_tenant references core.tenant (id) on delete cascade,
  entity_key text not null,
  document_id uuid not null,
  state text not null,
  breached_at timestamptz not null default now(),
  constraint pk_workflow_sla_breach primary key (tenant_id, entity_key, document_id, state)
);
create index if not exists ix_sla_breach_tenant on core.workflow_sla_breach (tenant_id);

alter table core.workflow_sla_breach enable row level security;
alter table core.workflow_sla_breach force row level security;
drop policy if exists engine_all on core.workflow_sla_breach;
create policy engine_all on core.workflow_sla_breach
  for all to erp_engine using (true) with check (true);
drop policy if exists tenant_isolation on core.workflow_sla_breach;
create policy tenant_isolation on core.workflow_sla_breach
  for all to public, anon, authenticated using (false);

-- Fan out meta_changed for the compiler cache (like meta.view, 0021).
create or replace function meta.notify_meta_changed()
returns trigger
language plpgsql
security definer
set search_path = meta, pg_temp
as $$
declare
  scope text;
begin
  if TG_TABLE_NAME = 'entity' then
    scope := coalesce(NEW.key, OLD.key);
  elsif TG_TABLE_NAME = 'field' then
    scope := coalesce(NEW.entity_key, OLD.entity_key);
  elsif TG_TABLE_NAME = 'view' then
    scope := coalesce(NEW.entity_key, OLD.entity_key);
  elsif TG_TABLE_NAME = 'patch' then
    scope := coalesce(NEW.target, OLD.target);
  elsif TG_TABLE_NAME = 'permission' then
    scope := coalesce(NEW.entity_key, OLD.entity_key);
  elsif TG_TABLE_NAME = 'workflow' then
    scope := coalesce(NEW.entity_key, OLD.entity_key);
  else
    scope := TG_TABLE_NAME;
  end if;
  perform pg_notify('meta_changed', json_build_object('scope', scope, 'table', TG_TABLE_NAME)::text);
  return coalesce(NEW, OLD);
end;
$$;

drop trigger if exists trg_workflow_meta_changed on meta.workflow;
create trigger trg_workflow_meta_changed
  after insert or update or delete on meta.workflow
  for each row execute function meta.notify_meta_changed();

revoke all on table meta.workflow from public, anon, authenticated;
revoke all on table core.workflow_sla_breach from public, anon, authenticated;
revoke all on function meta.notify_meta_changed() from public, anon, authenticated;
grant execute on function meta.notify_meta_changed() to erp_engine;
