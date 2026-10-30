-- Monthly partitioning + retention for the audit change log (issue #28,
-- ARCHITECTURE.md §19). Forward-only: never edit 0001–0018.
--
-- What this migration does:
--   1. Hardens audit.log_change() so permission/membership tables can be
--      audited: the tenant falls back to ``app.tenant_id`` when the row
--      itself carries none (meta.permission / meta.record_rule are global
--      catalog tables), and a write outside any tenant context is skipped
--      instead of breaking. document_id stays NULL for rows without a
--      single ``id`` column (core.user_role has a composite key), so
--      audit.change_log.document_id becomes nullable.
--   2. Converts audit.change_log to native RANGE partitioning on
--      ``created_at`` (pg_partman is not available). The primary key becomes
--      (id, created_at) because a partitioned unique constraint must
--      include the partition key. Existing rows are copied into monthly
--      partitions (backfilled from the oldest row through the current
--      month); a DEFAULT partition guarantees no insert can ever fail for
--      lack of a partition. The old table is dropped in this same
--      transaction after the copy count is verified.
--   3. Adds audit.ensure_partitions(months_ahead) and
--      audit.drop_expired_partitions(retention_months), both SECURITY
--      DEFINER with a fixed search_path; EXECUTE is granted only to
--      erp_worker. Retention 0 (the default) keeps everything forever.
--   4. Attaches the audit_change trigger to core.role, core.user_role,
--      meta.permission, meta.record_rule and the tenant-scoped
--      meta.customization layer, so permission and membership changes leave
--      rows in audit.change_log. Pure-global identity tables (core.tenant,
--      core."user", core.platform_admin) are deliberately skipped: they
--      carry no tenant_id, so their rows could never satisfy the forced
--      tenant_isolation policy.
--
-- Roll back by hand (only before any later migration touches these
-- objects): detach and drop every change_log_* partition, recreate the
-- unpartitioned table from 0001 (document_id not null), copy the rows
-- back, re-apply the 0002 policy/grants, drop the two functions, restore
-- audit.log_change() from 0003, and drop the five triggers added below.
set lock_timeout = '5s';

-- ---------------------------------------------------------------------------
-- 1. Harden the trigger function first: existing entity writes are
--    unaffected (their rows always carry tenant_id and id).
-- ---------------------------------------------------------------------------
create or replace function audit.log_change()
returns trigger language plpgsql as $$
declare
  v_old jsonb := case when tg_op in ('UPDATE', 'DELETE') then to_jsonb(old) end;
  v_new jsonb := case when tg_op in ('INSERT', 'UPDATE') then to_jsonb(new) end;
  v_diff jsonb;
  v_tenant uuid;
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

  -- Tenant-scoped rows carry their own tenant; global catalog rows
  -- (meta.permission, meta.record_rule) borrow the acting tenant so the
  -- forced tenant_isolation policy still holds. Outside any tenant context
  -- (module sync) there is nothing attributable: skip instead of breaking
  -- the write.
  v_tenant := (coalesce(v_new, v_old) ->> 'tenant_id')::uuid;
  if v_tenant is null then
    v_tenant := nullif(current_setting('app.tenant_id', true), '')::uuid;
  end if;
  if v_tenant is null then
    return coalesce(new, old);
  end if;

  -- Rows without a single id column (core.user_role's composite key) keep
  -- a NULL document_id rather than failing the insert.
  insert into audit.change_log (tenant_id, entity, document_id, action, diff, actor)
  values (
    v_tenant,
    tg_table_schema || '.' || tg_table_name,
    (coalesce(v_new, v_old) ->> 'id')::uuid,
    lower(tg_op),
    v_diff,
    nullif(current_setting('app.user_id', true), '')::uuid
  );
  return coalesce(new, old);
end $$;

-- ---------------------------------------------------------------------------
-- 2. Partition maintenance functions (SECURITY DEFINER: only the worker
--    runs them, and partition DDL must not depend on the caller's rights).
-- ---------------------------------------------------------------------------
create or replace function audit.ensure_partitions(months_ahead int default 3)
returns text[]
language plpgsql
security definer
set search_path = pg_catalog, audit
as $$
declare
  m timestamptz;
  pname text;
  created text[] := '{}';
begin
  if months_ahead < 0 then
    raise exception 'months_ahead must be >= 0, got %', months_ahead;
  end if;
  for i in 0..months_ahead loop
    m := date_trunc('month', now() + (i || ' months')::interval);
    pname := 'change_log_' || to_char(m, 'YYYY_MM');
    if not exists (select 1 from pg_class where relname = pname and relnamespace = 'audit'::regnamespace) then
      execute format(
        'create table audit.%I partition of audit.change_log for values from (%L) to (%L)',
        pname, m, m + interval '1 month');
      created := created || pname;
    end if;
  end loop;
  if not exists (select 1 from pg_class where relname = 'change_log_default' and relnamespace = 'audit'::regnamespace) then
    execute 'create table audit.change_log_default partition of audit.change_log default';
    created := created || 'change_log_default';
  end if;
  return created;
end $$;

create or replace function audit.drop_expired_partitions(retention_months int default 0)
returns text[]
language plpgsql
security definer
set search_path = pg_catalog, audit
as $$
declare
  cutoff timestamptz;
  r record;
  upper timestamptz;
  dropped text[] := '{}';
begin
  -- 0 (and negatives/NULL) mean keep forever: retention is opt-in.
  if retention_months is null or retention_months <= 0 then
    return '{}';
  end if;
  -- Keep the newest `retention_months` calendar months including the
  -- current one; drop whole partitions that end on or before the cutoff.
  cutoff := date_trunc('month', now()) - ((retention_months - 1) || ' months')::interval;
  for r in
    select c.relname as name, pg_get_expr(c.relpartbound, c.oid) as bound
      from pg_class c
      join pg_inherits i on i.inhrelid = c.oid
     where i.inhparent = 'audit.change_log'::regclass
  loop
    if r.bound is null or r.bound = 'DEFAULT' then
      continue; -- the default partition is never dropped
    end if;
    upper := substring(r.bound from 'TO \(''([^'']+)''\)')::timestamptz;
    if upper is null or upper > cutoff or upper > now() then
      continue; -- unparseable, retained, or current/future: never drop
    end if;
    execute format('alter table audit.change_log detach partition audit.%I', r.name);
    execute format('drop table audit.%I', r.name);
    dropped := dropped || r.name;
  end loop;
  return dropped;
end $$;

revoke all on function audit.ensure_partitions(int) from public;
revoke all on function audit.drop_expired_partitions(int) from public;
grant execute on function audit.ensure_partitions(int) to erp_worker;
grant execute on function audit.drop_expired_partitions(int) to erp_worker;

-- ---------------------------------------------------------------------------
-- 3. Convert change_log to a partitioned table, preserving every row.
-- ---------------------------------------------------------------------------
create table audit.change_log_new (
  id uuid not null default core.uuid_v7(),
  tenant_id uuid not null,
  entity text not null,
  document_id uuid,
  action text not null,
  diff jsonb not null default '{}',
  actor uuid,
  created_at timestamptz not null default now(),
  constraint pk_change_log_new primary key (id, created_at)
) partition by range (created_at);

-- Backfill monthly partitions from the oldest existing row through the
-- current month plus three ahead, so the copy below routes every row.
do $$
declare
  lo timestamptz;
  m timestamptz;
  hi timestamptz;
begin
  select date_trunc('month', min(created_at)) into lo from audit.change_log;
  if lo is null then
    lo := date_trunc('month', now());
  end if;
  hi := date_trunc('month', now()) + interval '3 months';
  m := lo;
  while m <= hi loop
    execute format(
      'create table if not exists audit.%I partition of audit.change_log_new for values from (%L) to (%L)',
      'change_log_' || to_char(m, 'YYYY_MM'), m, m + interval '1 month');
    m := m + interval '1 month';
  end loop;
  execute 'create table if not exists audit.change_log_default partition of audit.change_log_new default';
end $$;

insert into audit.change_log_new select * from audit.change_log;

do $$
declare
  old_count bigint;
  new_count bigint;
begin
  select count(*) into old_count from audit.change_log;
  select count(*) into new_count from audit.change_log_new;
  if old_count <> new_count then
    raise exception 'audit partition copy lost rows: % of %', new_count, old_count;
  end if;
end $$;

alter table audit.change_log rename to change_log_legacy;
alter table audit.change_log_new rename to change_log;
drop table audit.change_log_legacy;

-- Indexes: the tenant/document lookup from 0001 plus the timeline access
-- path (tenant, entity, document, newest first).
create index ix_change_log_tenant_doc on audit.change_log (tenant_id, document_id);
create index ix_change_log_timeline
  on audit.change_log (tenant_id, entity, document_id, created_at desc, id desc);

-- RLS (policies live on the partitioned parent and cover every partition).
alter table audit.change_log enable row level security;
alter table audit.change_log force row level security;
drop policy if exists tenant_isolation on audit.change_log;
create policy tenant_isolation on audit.change_log
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

-- Single data path (§6.4, §23): only the engine writes audit rows.
grant select, insert on audit.change_log to erp_engine;
revoke all on audit.change_log from public, anon, authenticated;

-- ---------------------------------------------------------------------------
-- 4. Audit permission and membership changes with the same trigger.
--    core.role / core.user_role / meta.customization are tenant-scoped;
--    meta.permission / meta.record_rule borrow the acting tenant (§19).
-- ---------------------------------------------------------------------------
drop trigger if exists audit_change on core.role;
create trigger audit_change after insert or update or delete on core.role
  for each row execute function audit.log_change();

drop trigger if exists audit_change on core.user_role;
create trigger audit_change after insert or update or delete on core.user_role
  for each row execute function audit.log_change();

drop trigger if exists audit_change on meta.permission;
create trigger audit_change after insert or update or delete on meta.permission
  for each row execute function audit.log_change();

drop trigger if exists audit_change on meta.record_rule;
create trigger audit_change after insert or update or delete on meta.record_rule
  for each row execute function audit.log_change();

drop trigger if exists audit_change on meta.customization;
create trigger audit_change after insert or update or delete on meta.customization
  for each row execute function audit.log_change();
