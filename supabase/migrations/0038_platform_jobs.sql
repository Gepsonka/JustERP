-- Platform module-operation jobs (issue #104 slice 2, #83 jobs item).
--
-- Database-level install/upgrade/uninstall run as background jobs so the
-- API can return 202 immediately and operators can poll for progress.
-- One row per operation is the job record, the progress report, the safe
-- log, and the audit trail (who requested it, when, what happened).
--
-- The table is platform-global on purpose: it has no tenant column, and
-- RLS is forced with NO engine policy, so tenant-scoped engine sessions
-- (and therefore tenant admins) see no rows. Only the owner role used by
-- the platform API/CLI paths (guarded by the platform_admin claim, §15.1)
-- reads and writes it. That is also why there are no grants to
-- erp_engine/erp_worker: any engine read must fail closed.
--
-- States: queued -> running -> succeeded | failed. Progress is a small
-- JSON object the runner updates stepwise (step name, migration x of y,
-- metadata sync step); log holds safe one-line entries (never secrets,
-- never passwords, never the service key). Module states in
-- meta.installed_module stay the source of truth for availability; a job
-- that fails mid-migration leaves the module in to_upgrade with the
-- reason on the job row, so a re-run is idempotent and the failure is
-- visible.
--
-- Manual rollback: drop table core.platform_job.
set lock_timeout = '5s';

create table core.platform_job (
  id uuid constraint pk_platform_job primary key default core.uuid_v7(),
  operation text not null
    constraint ck_platform_job_operation
    check (operation in ('install', 'upgrade', 'uninstall')),
  module text not null
    constraint ck_platform_job_module_length
    check (char_length(module) between 1 and 64),
  state text not null default 'queued'
    constraint ck_platform_job_state
    check (state in ('queued', 'running', 'succeeded', 'failed')),
  requested_by uuid,
  progress jsonb not null default '{}'
    constraint ck_platform_job_progress_object check (jsonb_typeof(progress) = 'object'),
  log text not null default '',
  error text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  finished_at timestamptz
);

create index ix_platform_job_state_created
  on core.platform_job (state, created_at desc);
create index ix_platform_job_module_created
  on core.platform_job (module, created_at desc);

alter table core.platform_job enable row level security;
alter table core.platform_job force row level security;

revoke all on core.platform_job from public, anon, authenticated;
