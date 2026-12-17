-- 0043: workflow engine storage (issue #44, ARCHITECTURE.md §16).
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

-- ``meta.workflow`` writes publish ``meta_changed`` from the engine
-- (``erp_core.kernel.meta_changed``, issue #361): no trigger.

revoke all on table meta.workflow from public;
revoke all on table core.workflow_sla_breach from public;
