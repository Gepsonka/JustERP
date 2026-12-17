-- Bring entity tables and the outbox in line with ARCHITECTURE.md §6.2–§6.4, §13.1, §19.
-- Forward-only (never edit 0001/0002).
set lock_timeout = '5s';

-- Real UUID v7 (time-ordered). Volatile: a new value per call.
create or replace function core.uuid_v7()
returns uuid language sql volatile as $$
  select encode(
    set_bit(set_bit(
      overlay(uuid_send(gen_random_uuid())
        placing substring(int8send(floor(extract(epoch from clock_timestamp()) * 1000)::bigint) from 3)
        from 1 for 6),
      52, 1), 53, 1),
    'hex')::uuid
$$;

-- Idempotent standards for an entity table: columns, grants, indexes. The audit
-- trail is written by the engine's kernel write hook (erp_core.kernel.audit).
-- Called by create_entity_table, and directly to upgrade tables created by the 0001 helper.
create or replace function core.apply_entity_standards(p_schema text, p_table text, p_is_child boolean default false)
returns void language plpgsql as $$
begin
  execute format('alter table %I.%I add column if not exists deleted_at timestamptz', p_schema, p_table);

  if p_is_child then
    execute format(
      'alter table %I.%I
         add column if not exists parent_id uuid not null,
         add column if not exists parent_field text not null,
         add column if not exists idx integer not null default 0',
      p_schema, p_table);
    execute format('create index if not exists %I on %I.%I (parent_id, parent_field, idx)',
      'ix_' || p_table || '_parent', p_schema, p_table);
  end if;

  -- Single data path (§6.4, §23): only the engine touches business tables.
  execute format('grant usage on schema %I to erp_engine', p_schema);
  execute format('grant select, insert, update, delete on %I.%I to erp_engine', p_schema, p_table);
  execute format('revoke all on %I.%I from public', p_schema, p_table);

  execute format('create index if not exists %I on %I.%I (tenant_id)', 'ix_' || p_table || '_tenant_id', p_schema, p_table);
end $$;

-- Standard entity-table helper (§6.2, §6.3). Child tables get no naming-series name.
create or replace function core.create_entity_table(p_schema text, p_table text, p_is_child boolean default false)
returns void language plpgsql as $$
begin
  execute format($q$
    create table if not exists %I.%I (
      id uuid primary key default core.uuid_v7(),
      tenant_id uuid not null,
      name text %s,
      docstatus smallint not null default 0 check (docstatus in (0,1,2)),
      workflow_state text,
      owner_id uuid,
      created_at timestamptz not null default now(),
      created_by uuid,
      modified_at timestamptz not null default now(),
      modified_by uuid,
      version integer not null default 1,
      custom jsonb not null default '{}' check (jsonb_typeof(custom) = 'object'),
      deleted_at timestamptz
      %s
    )$q$,
    p_schema, p_table,
    case when p_is_child then '' else 'not null' end,
    case when p_is_child then '' else ', unique (tenant_id, name)' end);
  perform core.apply_entity_standards(p_schema, p_table, p_is_child);
end $$;

-- Outbox shape from §13.1. Custom events (ctx.emit) may have no document.
alter table events.outbox rename column topic to event_type;
alter table events.outbox
  add column entity_key text,
  add column document_id uuid,
  add column dispatched_at timestamptz,
  drop column status;
drop index if exists events.ix_outbox_status;
create index ix_outbox_pending on events.outbox (created_at) where dispatched_at is null;
create index ix_outbox_tenant_doc on events.outbox (tenant_id, document_id);

-- Let the migration/test role act as the engine (PG16+ needs SET explicitly). No inheritance.
grant erp_engine to current_user with set true, inherit false;

-- Internal tables are engine-only too.
revoke all on all tables in schema core, meta, audit, events from public;
