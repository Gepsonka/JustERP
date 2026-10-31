-- Index management for sorts, keyset paging and custom-field filters
-- (issue #173, ARCHITECTURE.md §6.5, ADR 0006). Forward-only.
--
-- What this migration adds:
-- 1. core.apply_entity_standards now also creates (tenant_id, id) for
--    keyset paging and (tenant_id, modified_at desc, id) for the default
--    sort, then re-runs over every active meta.entity row to backfill
--    existing tables (fresh installs get them from create_entity_table).
-- 2. core.ensure_field_index / core.drop_field_index: admin-path helpers
--    for one (tenant_id, <column>, id) index per sortable in_list_view /
--    search_field column. Called by the metadata sync after module
--    migrations add the columns (migrations run before the sync, so the
--    columns exist). Plain CREATE INDEX inside the caller's transaction:
--    CREATE INDEX CONCURRENTLY cannot run in a transaction block, so big
--    tenants add indexes online by hand (tenants runbook) instead.
-- 3. core.ensure_custom_field_index / core.drop_custom_field_index:
--    admin-only per-tenant partial expression indexes for custom fields
--    used in filters, named <table>_cf_<field>_<tenant8> with a per-tenant
--    cap (default 20, overridable per tenant). Nothing is created on the
--    request path: the worker's maintenance job only proposes candidates
--    (core.custom_field_index_proposal) and drops orphans.
-- 4. core.propose_custom_field_indexes / core.drop_orphan_custom_field_indexes:
--    worker-called (SECURITY DEFINER, granted to erp_worker only) helpers
--    behind the daily maintenance job.
-- 5. A core.managed_index registry so every engine-managed index is
--    attributable; the drop helpers refuse unmanaged names.
--
-- Role matrix (asserted in supabase/tests/019_entity_indexes_test.sql):
-- ensure_* and propose_* are admin-only; erp_worker additionally gets
-- EXECUTE on the drop_* helpers for orphan cleanup; erp_engine gets
-- nothing (the engine never creates indexes at request time).

set lock_timeout = '5s';

-- ---------------------------------------------------------------------------
-- Registry and quota/proposal tables (admin-only; deny-by-default RLS).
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

-- Deny-by-default: RLS enabled and forced with no policies, all access
-- goes through SECURITY DEFINER helpers below.
alter table core.managed_index enable row level security;
alter table core.managed_index force row level security;
alter table core.custom_field_index_quota enable row level security;
alter table core.custom_field_index_quota force row level security;
alter table core.custom_field_index_proposal enable row level security;
alter table core.custom_field_index_proposal force row level security;

revoke all on core.managed_index from public, anon, authenticated;
revoke all on core.custom_field_index_quota from public, anon, authenticated;
revoke all on core.custom_field_index_proposal from public, anon, authenticated;

-- Inert tenant scoping (no role holds privileges on these tables; every
-- access goes through the SECURITY DEFINER helpers). The 009 safety net
-- requires every in-scope table to carry a policy mentioning
-- app.tenant_id, and a future grant would then scope correctly.
-- Field-kind registry rows are global (tenant_id null) and stay visible.
create policy tenant_isolation on core.managed_index
  using (tenant_id is null
    or tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id is null
    or tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
create policy tenant_isolation on core.custom_field_index_quota
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
create policy tenant_isolation on core.custom_field_index_proposal
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

-- ---------------------------------------------------------------------------
-- Naming helpers (immutable, no DB access).
-- ---------------------------------------------------------------------------

-- Deterministic per-field column index name. Engine-internal: hash-truncate
-- past the 63-byte identifier limit so sync never fails on long names.
create or replace function core.field_index_name(p_table text, p_column text)
returns text language sql immutable as $$
  select case
    when octet_length('ix_' || p_table || '_tenant_id_' || p_column) <= 63
      then 'ix_' || p_table || '_tenant_id_' || p_column
    else substr('ix_' || p_table || '_tenant_id_' || p_column, 1, 55)
      || '_' || substr(md5('ix_' || p_table || '_tenant_id_' || p_column), 1, 7)
  end
$$;

-- Per-tenant custom-field index name: <table>_cf_<field>_<tenant8>.
-- Kept human-attributable on purpose (a stray index must name its owner),
-- so names past the limit raise instead of hashing (see ensure below).
create or replace function core.custom_field_index_name(p_table text, p_field text, p_tenant uuid)
returns text language sql immutable as $$
  select p_table || '_cf_' || p_field || '_' || substr(replace(p_tenant::text, '-', ''), 1, 8)
$$;

-- Extended-statistics object for one (table, field) expression. Shared by
-- all tenants of the table; hash-truncated like field index names.
create or replace function core.custom_field_stats_name(p_table text, p_field text)
returns text language sql immutable as $$
  select case
    when octet_length(p_table || '_' || p_field || '_cfstats') <= 63
      then p_table || '_' || p_field || '_cfstats'
    else substr(p_table || '_' || p_field || '_cfstats', 1, 55)
      || '_' || substr(md5(p_table || '_' || p_field || '_cfstats'), 1, 7)
  end
$$;

-- ---------------------------------------------------------------------------
-- Shared validation (private).
-- ---------------------------------------------------------------------------

create or replace function core._assert_simple_identifier(p_value text, p_what text)
returns void language plpgsql as $$
begin
  if p_value is null or p_value !~ '^[a-z_][a-z0-9_]*$' then
    raise exception 'invalid % identifier %', p_what, p_value
      using errcode = 'raise_exception';
  end if;
end;
$$;

-- Filter expression for one custom field. Mirrors the filter compiler
-- (packages/erp-core/src/erp_core/filters.py _cast_custom_text) exactly so
-- the planner can match the index to the query: bare extraction for
-- text-family types, CAST for the rest.
create or replace function core._custom_field_expression(p_field text, p_fieldtype text)
returns text language plpgsql as $$
begin
  perform core._assert_simple_identifier(p_field, 'custom field');
  case p_fieldtype
    when 'data', 'text', 'long_text', 'rich_text', 'select', 'attachment', 'image' then
      return format('((custom ->> %L))', p_field);
    when 'int' then
      return format('(CAST((custom ->> %L) AS BIGINT))', p_field);
    when 'decimal', 'currency', 'percent', 'quantity' then
      return format('(CAST((custom ->> %L) AS NUMERIC))', p_field);
    when 'check' then
      return format('(CAST((custom ->> %L) AS BOOLEAN))', p_field);
    when 'date' then
      return format('(CAST((custom ->> %L) AS DATE))', p_field);
    when 'datetime' then
      return format('(CAST((custom ->> %L) AS TIMESTAMPTZ))', p_field);
    when 'time' then
      return format('(CAST((custom ->> %L) AS TIME))', p_field);
    when 'link' then
      return format('(CAST((custom ->> %L) AS UUID))', p_field);
    else
      raise exception 'custom field type % is not indexable', p_fieldtype
        using errcode = 'raise_exception';
  end case;
end;
$$;

-- ---------------------------------------------------------------------------
-- Per-field column indexes (admin path: metadata sync, module migrations).
-- ---------------------------------------------------------------------------

create or replace function core.ensure_field_index(p_schema text, p_table text, p_column text)
returns text language plpgsql
set search_path = pg_catalog, pg_temp
security definer as $$
declare
  v_reg oid;
  v_coltype text;
  v_name text;
  v_qualified text;
begin
  perform core._assert_simple_identifier(p_schema, 'schema');
  perform core._assert_simple_identifier(p_table, 'table');
  perform core._assert_simple_identifier(p_column, 'column');
  if p_column in ('tenant_id', 'id', 'modified_at') then
    raise exception 'column % already has a dedicated access-path index', p_column
      using errcode = 'raise_exception';
  end if;
  v_reg := to_regclass(p_schema || '.' || p_table);
  if v_reg is null then
    raise exception 'table %.% does not exist', p_schema, p_table
      using errcode = 'raise_exception';
  end if;
  select format_type(a.atttypid, null) into v_coltype
    from pg_attribute a
    where a.attrelid = v_reg and a.attname = p_column and not a.attisdropped;
  if not found then
    raise exception 'column %.% does not exist', p_table, p_column
      using errcode = 'raise_exception';
  end if;
  if v_coltype not in ('text', 'character varying', 'integer', 'bigint', 'smallint',
      'numeric', 'boolean', 'date',
      'timestamp with time zone', 'timestamp without time zone',
      'time with time zone', 'time without time zone', 'uuid') then
    raise exception 'column %.% has non-sortable type %', p_table, p_column, v_coltype
      using errcode = 'raise_exception';
  end if;
  v_name := core.field_index_name(p_table, p_column);
  v_qualified := p_schema || '.' || v_name;
  if exists (
      select 1 from pg_class c
      where c.relnamespace = (select oid from pg_namespace where nspname = p_schema)
        and c.relname = v_name and c.relkind = 'i')
    and not exists (select 1 from core.managed_index where index_name = v_qualified) then
    raise exception 'index % already exists and is not engine-managed', v_qualified
      using errcode = 'raise_exception';
  end if;
  execute format(
    'create index if not exists %I on %I.%I (tenant_id, %I asc nulls last, id asc)',
    v_name, p_schema, p_table, p_column);
  insert into core.managed_index
    (index_name, short_name, schema_name, table_name, column_name, kind)
    values (v_qualified, v_name, p_schema, p_table, p_column, 'field')
    on conflict (index_name) do update set created_at = excluded.created_at;
  return v_name;
end;
$$;

create or replace function core.drop_field_index(p_schema text, p_table text, p_column text)
returns text language plpgsql
set search_path = pg_catalog, pg_temp
security definer as $$
declare
  v_name text;
  v_qualified text;
begin
  perform core._assert_simple_identifier(p_schema, 'schema');
  perform core._assert_simple_identifier(p_table, 'table');
  perform core._assert_simple_identifier(p_column, 'column');
  v_name := core.field_index_name(p_table, p_column);
  v_qualified := p_schema || '.' || v_name;
  if not exists (
      select 1 from core.managed_index
      where index_name = v_qualified and kind = 'field') then
    raise exception 'index % is not engine-managed; refusing to drop', v_qualified
      using errcode = 'raise_exception';
  end if;
  execute format('drop index if exists %I.%I', p_schema, v_name);
  delete from core.managed_index where index_name = v_qualified;
  return v_name;
end;
$$;

-- ---------------------------------------------------------------------------
-- Per-tenant custom-field expression indexes (admin-only creation).
-- ---------------------------------------------------------------------------

create or replace function core.ensure_custom_field_index(
  p_schema text, p_table text, p_field text, p_fieldtype text, p_tenant uuid)
returns text language plpgsql
set search_path = pg_catalog, pg_temp
security definer as $$
declare
  v_name text;
  v_qualified text;
  v_expr text;
  v_stats text;
  v_limit integer;
  v_count integer;
begin
  perform core._assert_simple_identifier(p_schema, 'schema');
  perform core._assert_simple_identifier(p_table, 'table');
  v_expr := core._custom_field_expression(p_field, p_fieldtype);
  if to_regclass(p_schema || '.' || p_table) is null then
    raise exception 'table %.% does not exist', p_schema, p_table
      using errcode = 'raise_exception';
  end if;
  if not exists (
      select 1 from meta.entity e
      where e.table_name = p_schema || '.' || p_table and e.is_active) then
    raise exception 'table %.% is not an active entity table', p_schema, p_table
      using errcode = 'raise_exception';
  end if;
  if not exists (select 1 from core.tenant t where t.id = p_tenant) then
    raise exception 'tenant % does not exist', p_tenant
      using errcode = 'raise_exception';
  end if;
  -- Only fields flagged for filtering get an index: a module-defined
  -- custom-storage field with in_filter, or a tenant customization with
  -- in_filter. Anything else the orphan sweep would drop overnight.
  if not exists (
      select 1 from meta.entity e
      join meta.field f on f.entity_key = e.key
      where e.table_name = p_schema || '.' || p_table
        and f.fieldname = p_field and f.storage = 'custom'
        and f.is_active and f.in_filter and f.fieldtype = p_fieldtype)
    and not exists (
      select 1 from meta.entity e
      join meta.customization cz on cz.target = e.key
      where e.table_name = p_schema || '.' || p_table
        and cz.tenant_id = p_tenant and cz.kind = 'custom_field'
        and cz.payload ->> 'name' = p_field
        and cz.payload ->> 'type' = p_fieldtype
        and (cz.payload ->> 'in_filter') = 'true') then
    raise exception 'custom field % is not flagged in_filter for tenant %', p_field, p_tenant
      using errcode = 'raise_exception';
  end if;
  v_name := core.custom_field_index_name(p_table, p_field, p_tenant);
  if octet_length(v_name) > 63 then
    raise exception 'custom-field index name % exceeds 63 bytes; use a shorter field name', v_name
      using errcode = 'raise_exception';
  end if;
  v_qualified := p_schema || '.' || v_name;
  if exists (select 1 from core.managed_index where index_name = v_qualified) then
    return v_name;
  end if;
  if exists (
      select 1 from pg_class c
      where c.relnamespace = (select oid from pg_namespace where nspname = p_schema)
        and c.relname = v_name and c.relkind = 'i') then
    raise exception 'index % already exists and is not engine-managed', v_qualified
      using errcode = 'raise_exception';
  end if;
  select coalesce((select max_indexes from core.custom_field_index_quota q
    where q.tenant_id = p_tenant), 20) into v_limit;
  select count(*) into v_count from core.managed_index m
    where m.kind = 'custom' and m.tenant_id = p_tenant;
  if v_count >= v_limit then
    raise exception 'per-tenant custom-field index quota exceeded for tenant % (% indexes)', p_tenant, v_limit
      using errcode = 'raise_exception';
  end if;
  execute format(
    'create index if not exists %I on %I.%I (%s) where tenant_id = %L and (custom ->> %L) is not null',
    v_name, p_schema, p_table, v_expr, p_tenant, p_field);
  -- One extended-statistics object per (table, field) expression, shared by
  -- all tenants: teaches the planner the expression's value distribution
  -- (the JSONB estimate miss from the benchmark).
  v_stats := core.custom_field_stats_name(p_table, p_field);
  execute format(
    'create statistics if not exists %I.%I on (%s) from %I.%I',
    p_schema, v_stats, v_expr, p_schema, p_table);
  insert into core.managed_index
    (index_name, short_name, schema_name, table_name, field_name, fieldtype,
     tenant_id, stats_name, kind)
    values (v_qualified, v_name, p_schema, p_table, p_field, p_fieldtype,
      p_tenant, v_stats, 'custom')
    on conflict (index_name) do nothing;
  execute format('analyze %I.%I', p_schema, p_table);
  return v_name;
end;
$$;

create or replace function core.drop_custom_field_index(
  p_schema text, p_table text, p_field text, p_tenant uuid)
returns text language plpgsql
set search_path = pg_catalog, pg_temp
security definer as $$
declare
  v_name text;
  v_qualified text;
  v_stats text;
begin
  perform core._assert_simple_identifier(p_schema, 'schema');
  perform core._assert_simple_identifier(p_table, 'table');
  perform core._assert_simple_identifier(p_field, 'custom field');
  v_name := core.custom_field_index_name(p_table, p_field, p_tenant);
  v_qualified := p_schema || '.' || v_name;
  select m.stats_name into v_stats from core.managed_index m
    where m.index_name = v_qualified and m.kind = 'custom';
  if not found then
    raise exception 'index % is not engine-managed; refusing to drop', v_qualified
      using errcode = 'raise_exception';
  end if;
  execute format('drop index if exists %I.%I', p_schema, v_name);
  delete from core.managed_index where index_name = v_qualified;
  if not exists (select 1 from core.managed_index m where m.stats_name = v_stats) then
    execute format('drop statistics if exists %I.%I', p_schema, v_stats);
  end if;
  return v_name;
end;
$$;

-- ---------------------------------------------------------------------------
-- Worker-called helpers: propose candidates, drop orphans.
-- ---------------------------------------------------------------------------

-- Insert 'pending' proposals for flagged custom fields on large entity
-- tables that have no managed index yet. Read-only except for the proposal
-- rows; the admin creates indexes explicitly via ensure_custom_field_index.
create or replace function core.propose_custom_field_indexes(p_row_threshold bigint default 100000)
returns integer language plpgsql
set search_path = pg_catalog, pg_temp
security definer as $$
declare
  v_inserted integer := 0;
begin
  if p_row_threshold is null or p_row_threshold < 0 then
    raise exception 'row threshold must be a non-negative integer'
      using errcode = 'raise_exception';
  end if;

  -- Module-defined custom-storage fields flagged in_filter ...
  with big_tables as (
    select split_part(e.table_name, '.', 1) as schema_name,
           split_part(e.table_name, '.', 2) as table_name,
           e.key as entity_key,
           c.reltuples::bigint as est_rows
      from meta.entity e
      join pg_namespace n on n.nspname = split_part(e.table_name, '.', 1)
      join pg_class c on c.relnamespace = n.oid
        and c.relname = split_part(e.table_name, '.', 2)
        and c.relkind = 'r'
      where e.is_active and c.reltuples >= p_row_threshold
  ),
  module_fields as (
    select b.schema_name, b.table_name, b.est_rows,
           f.fieldname as field_name, f.fieldtype as fieldtype,
           t.id as tenant_id
      from big_tables b
      join meta.field f on f.entity_key = b.entity_key
      join core.tenant t on true
      where f.storage = 'custom' and f.is_active and f.in_filter
        and f.fieldtype in ('data', 'text', 'long_text', 'rich_text', 'select',
          'attachment', 'image', 'int', 'decimal', 'currency', 'percent',
          'quantity', 'check', 'date', 'datetime', 'time', 'link')
  ),
  -- ... plus tenant customizations flagged in_filter.
  custom_fields as (
    select b.schema_name, b.table_name, b.est_rows,
           cz.payload ->> 'name' as field_name,
           cz.payload ->> 'type' as fieldtype,
           cz.tenant_id as tenant_id
      from big_tables b
      join meta.customization cz on cz.target = b.entity_key
      where cz.kind = 'custom_field'
        and (cz.payload ->> 'in_filter') = 'true'
        and cz.payload ->> 'type' in ('data', 'text', 'long_text', 'rich_text',
          'select', 'attachment', 'image', 'int', 'decimal', 'currency',
          'percent', 'quantity', 'check', 'date', 'datetime', 'time', 'link')
  ),
  candidates as (
    select * from module_fields
    union
    select * from custom_fields
  )
  insert into core.custom_field_index_proposal
    (tenant_id, schema_name, table_name, field_name, fieldtype, est_rows, reason)
    select c.tenant_id, c.schema_name, c.table_name, c.field_name, c.fieldtype,
           c.est_rows,
           format('table %s.%s holds ~%s rows and custom field %s is flagged in_filter with no index',
             c.schema_name, c.table_name, c.est_rows, c.field_name)
      from candidates c
      where not exists (
          select 1 from core.managed_index m
          where m.kind = 'custom' and m.schema_name = c.schema_name
            and m.table_name = c.table_name and m.field_name = c.field_name
            and m.tenant_id = c.tenant_id)
        and not exists (
          select 1 from core.custom_field_index_proposal p
          where p.status = 'pending' and p.tenant_id = c.tenant_id
            and p.schema_name = c.schema_name and p.table_name = c.table_name
            and p.field_name = c.field_name)
    on conflict do nothing;
  get diagnostics v_inserted = row_count;
  return v_inserted;
end;
$$;

-- Drop managed custom-field indexes whose tenant or field is gone, and
-- managed field indexes for deactivated fields/entities. Returns the
-- dropped short names.
create or replace function core.drop_orphan_custom_field_indexes()
returns text[] language plpgsql
set search_path = pg_catalog, pg_temp
security definer as $$
declare
  r record;
  v_entity text;
  v_field_alive boolean;
  v_dropped text[] := '{}';
begin
  for r in select * from core.managed_index m where m.kind = 'custom' loop
    if not exists (select 1 from core.tenant t where t.id = r.tenant_id) then
      perform core.drop_custom_field_index(r.schema_name, r.table_name, r.field_name, r.tenant_id);
      v_dropped := v_dropped || r.short_name;
      continue;
    end if;
    select e.key into v_entity from meta.entity e
      where e.table_name = r.schema_name || '.' || r.table_name;
    if not found then
      perform core.drop_custom_field_index(r.schema_name, r.table_name, r.field_name, r.tenant_id);
      v_dropped := v_dropped || r.short_name;
      continue;
    end if;
    select exists (
        select 1 from meta.field f
        where f.entity_key = v_entity and f.fieldname = r.field_name
          and f.storage = 'custom' and f.is_active and f.in_filter
          and f.fieldtype = r.fieldtype)
      or exists (
        select 1 from meta.customization cz
        where cz.tenant_id = r.tenant_id and cz.target = v_entity
          and cz.kind = 'custom_field' and cz.payload ->> 'name' = r.field_name
          and cz.payload ->> 'type' = r.fieldtype
          and (cz.payload ->> 'in_filter') = 'true')
      into v_field_alive;
    if not v_field_alive then
      perform core.drop_custom_field_index(r.schema_name, r.table_name, r.field_name, r.tenant_id);
      v_dropped := v_dropped || r.short_name;
    end if;
  end loop;

  for r in select * from core.managed_index m where m.kind = 'field' loop
    select e.key into v_entity from meta.entity e
      where e.table_name = r.schema_name || '.' || r.table_name and e.is_active;
    if found and exists (
        select 1 from meta.field f
        where f.entity_key = v_entity and f.fieldname = r.column_name
          and f.storage = 'column' and f.is_active) then
      continue;
    end if;
    perform core.drop_field_index(r.schema_name, r.table_name, r.column_name);
    v_dropped := v_dropped || r.short_name;
  end loop;
  return v_dropped;
end;
$$;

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

  -- Keyset paging (§24, ADR 0006): the cursor predicate always scopes the
  -- tenant, so the index leads with tenant_id.
  execute format('create index if not exists %I on %I.%I (tenant_id, id)',
    'ix_' || p_table || '_tenant_id_id', p_schema, p_table);
  -- Default sort is modified_at desc (never null: plain desc matches).
  execute format('create index if not exists %I on %I.%I (tenant_id, modified_at desc, id)',
    'ix_' || p_table || '_tenant_id_modified', p_schema, p_table);

  execute format('drop trigger if exists audit_change on %I.%I', p_schema, p_table);
  execute format(
    'create trigger audit_change after insert or update or delete on %I.%I
       for each row execute function audit.log_change()',
    p_schema, p_table);

  -- Lifecycle guards (0012 parents, 0013 children): kept verbatim so new
  -- tables carry the same backstops as existing ones.
  if p_is_child then
    execute format('drop trigger if exists child_lifecycle_immutable on %I.%I', p_schema, p_table);
    execute format(
      'create trigger child_lifecycle_immutable before insert or update or delete on %I.%I
         for each row execute function core.enforce_child_parent_lifecycle()',
      p_schema, p_table);
  else
    execute format('drop trigger if exists lifecycle_immutable on %I.%I', p_schema, p_table);
    execute format(
      'create trigger lifecycle_immutable before update or delete on %I.%I
         for each row execute function core.enforce_lifecycle_immutable()',
      p_schema, p_table);
  end if;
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

-- Backfill per-field (tenant_id, column, id) indexes for every active flagged
-- column field (in_list_view, in_filter, or a search field) with a sortable
-- column type. The metadata sync re-ensures these idempotently on every
-- module install, so this loop only matters for fields synced before 0024.
do $$
declare
  r record;
begin
  for r in
    select split_part(e.table_name, '.', 1) as s,
           split_part(e.table_name, '.', 2) as t,
           f.fieldname as c
      from meta.entity e
      join meta.field f on f.entity_key = e.key
      join pg_class cl on cl.relname = split_part(e.table_name, '.', 2)
        and cl.relnamespace =
          (select oid from pg_namespace where nspname = split_part(e.table_name, '.', 1))
      join pg_attribute a on a.attrelid = cl.oid
        and a.attname = f.fieldname and not a.attisdropped
      where e.is_active and f.is_active and f.storage = 'column'
        and (f.in_list_view or f.in_filter
          or f.fieldname = any (coalesce(e.search_fields, '{}')))
        and format_type(a.atttypid, null) in ('text', 'character varying',
          'integer', 'bigint', 'smallint', 'numeric', 'boolean', 'date',
          'timestamp with time zone', 'timestamp without time zone',
          'time with time zone', 'time without time zone', 'uuid')
        and f.fieldname not in ('tenant_id', 'id', 'modified_at')
  loop
    perform core.ensure_field_index(r.s, r.t, r.c);
  end loop;
end;
$$;

-- ---------------------------------------------------------------------------
-- Grants: engine creates nothing; worker drops orphans and proposes only.
-- ---------------------------------------------------------------------------

revoke all on function core._assert_simple_identifier(text, text) from public, anon, authenticated;
revoke all on function core._custom_field_expression(text, text) from public, anon, authenticated;
revoke all on function core.ensure_field_index(text, text, text) from public, anon, authenticated, erp_engine, erp_worker;
revoke all on function core.drop_field_index(text, text, text) from public, anon, authenticated, erp_engine;
revoke all on function core.ensure_custom_field_index(text, text, text, text, uuid) from public, anon, authenticated, erp_engine, erp_worker;
revoke all on function core.drop_custom_field_index(text, text, text, uuid) from public, anon, authenticated, erp_engine;
revoke all on function core.propose_custom_field_indexes(bigint) from public, anon, authenticated, erp_engine, erp_worker;
revoke all on function core.drop_orphan_custom_field_indexes() from public, anon, authenticated, erp_engine;
revoke all on function core.field_index_name(text, text) from public, anon, authenticated;
revoke all on function core.custom_field_index_name(text, text, uuid) from public, anon, authenticated;
revoke all on function core.custom_field_stats_name(text, text) from public, anon, authenticated;

-- Worker orphan cleanup only: drops refuse unmanaged names (registry check).
grant execute on function core.drop_field_index(text, text, text) to erp_worker;
grant execute on function core.drop_custom_field_index(text, text, text, uuid) to erp_worker;
grant execute on function core.propose_custom_field_indexes(bigint) to erp_worker;
grant execute on function core.drop_orphan_custom_field_indexes() to erp_worker;

comment on function core.ensure_field_index(text, text, text) is
  'Create one (tenant_id, column, id) access-path index (ADR 0006). Admin path only: called by metadata sync.';
comment on function core.ensure_custom_field_index(text, text, text, text, uuid) is
  'Create one per-tenant partial expression index <table>_cf_<field>_<tenant8> for custom-field filters (ADR 0006). Admin-only; nothing is created on the request path.';
