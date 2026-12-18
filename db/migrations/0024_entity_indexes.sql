-- Index management for sorts, keyset paging and custom-field filters
-- (issue #173, ARCHITECTURE.md §6.5, ADR 0006). Forward-only.
--
-- What this migration adds:
-- 1. core.apply_entity_standards now also creates (tenant_id, id) for
--    keyset paging and (tenant_id, modified_at desc, id) for the default
--    sort, then re-runs over every active meta.entity row to backfill
--    existing tables (fresh installs get them from create_entity_table).
-- 2. A core.managed_index registry so every engine-managed index is
--    attributable, plus the per-tenant custom-field index quota and the
--    proposal table the worker's maintenance job fills.
--
-- Creating and dropping the indexes, the naming, the quota and the
-- registry rule (an unmanaged name is never dropped) are Python:
-- erp_core.metadata.indexes (issue #362).

set lock_timeout = '5s';

-- ---------------------------------------------------------------------------
-- Registry and quota/proposal tables.
-- ---------------------------------------------------------------------------

create table if not exists core.managed_index (
  index_name text constraint pk_managed_index primary key,
  short_name text not null,
  schema_name text not null,
  table_name text not null,
  column_name text,
  field_name text,
  fieldtype text,
  tenant_id uuid,
  stats_name text,
  kind text not null
    constraint ck_managed_index_kind check (kind in ('field', 'custom')),
  created_at timestamptz not null default now(),
  note text,
  constraint ck_managed_index_kind_fields check (
    (kind = 'field' and column_name is not null and field_name is null
       and tenant_id is null and fieldtype is null)
    or (kind = 'custom' and column_name is null and field_name is not null
       and tenant_id is not null and fieldtype is not null)
  )
);

create table if not exists core.custom_field_index_quota (
  tenant_id uuid constraint pk_custom_field_index_quota primary key,
  max_indexes integer not null
    constraint ck_custom_field_index_quota_range check (max_indexes > 0 and max_indexes <= 200),
  updated_at timestamptz not null default now()
);

create table if not exists core.custom_field_index_proposal (
  id uuid constraint pk_custom_field_index_proposal primary key default core.uuid_v7(),
  tenant_id uuid not null,
  schema_name text not null,
  table_name text not null,
  field_name text not null,
  fieldtype text not null,
  est_rows bigint not null,
  reason text not null,
  status text not null default 'pending'
    constraint ck_custom_field_index_proposal_status
    check (status in ('pending', 'approved', 'rejected', 'created')),
  created_at timestamptz not null default now(),
  decided_at timestamptz
);

create unique index if not exists uq_custom_field_index_proposal_pending
  on core.custom_field_index_proposal (tenant_id, schema_name, table_name, field_name)
  where status = 'pending';

-- Field-kind registry rows are global (tenant_id null).

-- ---------------------------------------------------------------------------
-- Default access-path indexes for every entity table.
-- ---------------------------------------------------------------------------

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
  execute format('revoke all on %I.%I from public', p_schema, p_table);

  execute format('create index if not exists %I on %I.%I (tenant_id)', 'ix_' || p_table || '_tenant_id', p_schema, p_table);

  -- Keyset paging (§24, ADR 0006): the cursor predicate always scopes the
  -- tenant, so the index leads with tenant_id. Unique, so composite
  -- (tenant_id, <link>) foreign keys can target it (issue #343).
  execute format('create unique index if not exists %I on %I.%I (tenant_id, id)',
    'ix_' || p_table || '_tenant_id_id', p_schema, p_table);
  -- Default sort is modified_at desc (never null: plain desc matches).
  execute format('create index if not exists %I on %I.%I (tenant_id, modified_at desc, id)',
    'ix_' || p_table || '_tenant_id_modified', p_schema, p_table);

end;
$$;

-- Backfill existing entity tables (fresh installs get the indexes from
-- create_entity_table via apply_entity_standards above). meta.entity rows
-- exist wherever modules are installed; tables for not-installed modules
-- do not exist yet and are covered on install.
do $$
declare
  r record;
begin
  for r in select table_name, is_child from meta.entity where is_active loop
    perform core.apply_entity_standards(
      split_part(r.table_name, '.', 1), split_part(r.table_name, '.', 2), r.is_child);
  end loop;
end;
$$;
