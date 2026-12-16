-- Monthly partitioning + retention for the audit change log (issue #28,
-- ARCHITECTURE.md §19).
--
-- What this migration does:
--   1. Converts audit.change_log to native RANGE partitioning on
--      ``created_at`` (pg_partman is not available). The primary key is
--      (id, created_at) because a partitioned unique constraint must
--      include the partition key. Monthly partitions are created from the
--      oldest existing row through the current month plus three ahead; a
--      DEFAULT partition guarantees no insert can ever fail for lack of a
--      partition. ``document_id`` is nullable (rows without a single ``id``
--      column, such as core.user_role's composite key, keep it NULL), and
--      ``request_id`` names the API request that wrote the row.
--   2. Leaves the audit rows themselves to the engine: the kernel
--      after-write hook (erp_core.kernel.audit, issue #357) writes one row
--      per changed row of every audited table, and the worker's daily
--      audit.maintenance job creates and drops partitions (DDL, run by
--      erp_worker, the owner of the table since 0020).
set lock_timeout = '5s';

-- ---------------------------------------------------------------------------
-- 1. Convert change_log to a partitioned table, preserving every row.
-- ---------------------------------------------------------------------------
create table audit.change_log_new (
  id uuid not null default core.uuid_v7(),
  tenant_id uuid not null,
  entity text not null,
  document_id uuid,
  action text not null,
  diff jsonb not null default '{}',
  actor uuid,
  request_id text,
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

insert into audit.change_log_new (id, tenant_id, entity, document_id, action, diff, actor, created_at)
  select id, tenant_id, entity, document_id, action, diff, actor, created_at from audit.change_log;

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

-- Single data path (§6.4, §23): only the engine writes audit rows.
grant select, insert on audit.change_log to erp_engine;
revoke all on audit.change_log from public;
