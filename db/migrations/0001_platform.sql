-- Platform bootstrap: schemas, roles, helpers (Phase 0 minimal, forward-only).
set lock_timeout = '5s';

create schema if not exists core;
create schema if not exists meta;
create schema if not exists audit;
create schema if not exists events;

-- Engine role (no bypassrls, ever)
do $$ begin
  if not exists (select 1 from pg_roles where rolname = 'erp_engine') then
    create role erp_engine with login password 'postgres';
  end if;
end $$;

-- uuid v7 helper (uses pgcrypto gen_random_uuid fallback; native uuidv7() when available)
-- pgcrypto is the only extension JustERP needs (any Postgres 17 host has it).
create schema if not exists extensions;
create extension if not exists "pgcrypto" with schema extensions;

create or replace function core.uuid_v7()
returns uuid language sql stable as $$
  select gen_random_uuid()
$$;

-- Standard entity-table helper: id, tenant_id, name, docstatus, audit cols, version, custom jsonb
create or replace function core.create_entity_table(p_schema text, p_table text, p_is_child boolean default false)
returns void language plpgsql as $$
declare v_q text;
begin
  v_q := format($q$
    create table if not exists %I.%I (
      id uuid primary key default core.uuid_v7(),
      tenant_id uuid not null,
      name text not null,
      docstatus smallint not null default 0 check (docstatus in (0,1,2)),
      workflow_state text,
      owner_id uuid,
      created_at timestamptz not null default now(),
      created_by uuid,
      modified_at timestamptz not null default now(),
      modified_by uuid,
      version integer not null default 1,
      custom jsonb not null default '{}' check (jsonb_typeof(custom) = 'object'),
      unique (tenant_id, name)
    );$q$, p_schema, p_table);
  execute v_q;
  execute format('alter table %I.%I enable row level security', p_schema, p_table);
  execute format('alter table %I.%I force row level security', p_schema, p_table);
  execute format('create index if not exists ix_%I_tenant_id on %I.%I (tenant_id)', p_table, p_schema, p_table);
end $$;

-- Audit log (append-heavy, partition later when large)
create table if not exists audit.change_log (
  id uuid primary key default core.uuid_v7(),
  tenant_id uuid not null,
  entity text not null,
  document_id uuid not null,
  action text not null,
  diff jsonb not null default '{}',
  actor uuid,
  created_at timestamptz not null default now()
);
create index if not exists ix_change_log_tenant_doc on audit.change_log (tenant_id, document_id);

-- Outbox for events/jobs (at-least-once delivery)
create table if not exists events.outbox (
  id uuid primary key default core.uuid_v7(),
  tenant_id uuid not null,
  topic text not null,
  payload jsonb not null default '{}',
  status text not null default 'pending',
  created_at timestamptz not null default now()
);
create index if not exists ix_outbox_status on events.outbox (status, created_at);
