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

-- Audit trigger: one change_log row per write, same transaction (§19).
create or replace function audit.log_change()
returns trigger language plpgsql as $$
declare
  v_old jsonb := case when tg_op in ('UPDATE', 'DELETE') then to_jsonb(old) end;
  v_new jsonb := case when tg_op in ('INSERT', 'UPDATE') then to_jsonb(new) end;
  v_diff jsonb;
begin
  if tg_op = 'UPDATE' then
    select coalesce(jsonb_object_agg(n.key, jsonb_build_object('old', v_old -> n.key, 'new', n.value)), '{}')
      into v_diff
      from jsonb_each(v_new) n
     where n.key not in ('modified_at', 'modified_by', 'version')
       and (v_old -> n.key) is distinct from n.value;
    if v_diff = '{}' then
      return new;
    end if;
  else
    v_diff := coalesce(v_new, v_old);
  end if;

  insert into audit.change_log (tenant_id, entity, document_id, action, diff, actor)
  values (
    (coalesce(v_new, v_old) ->> 'tenant_id')::uuid,
    tg_table_schema || '.' || tg_table_name,
    (coalesce(v_new, v_old) ->> 'id')::uuid,
    lower(tg_op),
    v_diff,
    nullif(current_setting('app.user_id', true), '')::uuid
  );
  return coalesce(new, old);
end $$;

-- Idempotent standards for an entity table: columns, RLS policy, grants, indexes, audit trigger.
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

  execute format('alter table %I.%I enable row level security', p_schema, p_table);
  execute format('alter table %I.%I force row level security', p_schema, p_table);
  execute format('drop policy if exists tenant_isolation on %I.%I', p_schema, p_table);
  execute format(
    $p$create policy tenant_isolation on %I.%I
         using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
         with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)$p$,
    p_schema, p_table);

  -- Single data path (§6.4, §23): only the engine touches business tables.
  execute format('grant usage on schema %I to erp_engine', p_schema);
  execute format('grant select, insert, update, delete on %I.%I to erp_engine', p_schema, p_table);
  execute format('revoke all on %I.%I from public, anon, authenticated', p_schema, p_table);

  execute format('create index if not exists %I on %I.%I (tenant_id)', 'ix_' || p_table || '_tenant_id', p_schema, p_table);

  execute format('drop trigger if exists audit_change on %I.%I', p_schema, p_table);
  execute format(
    'create trigger audit_change after insert or update or delete on %I.%I
       for each row execute function audit.log_change()',
    p_schema, p_table);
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
grant erp_engine to postgres with set true, inherit false;

-- Internal tables are engine-only too.
revoke all on all tables in schema core, meta, audit, events from public, anon, authenticated;
