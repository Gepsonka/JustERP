-- Compliance module tables (issue #71, ARCHITECTURE.md §19).
--
-- Tenant data export (GDPR access requests and the hosted offboarding path)
-- and personal data anonymization. Everything lives in the module schema
-- `compliance`: the kernel only carries the `personal_data` field flag
-- (platform migration 0056) and never imports this module (§9.11).
--
-- `compliance.export_job` is the record of one export: the API creates the
-- row, runs the export inline in the request (keyset-paged reads inside the
-- request-scoped tenant transaction/RLS, streamed into a ZIP in S3), and
-- serves status, progress and the short-lived download from it. Full
-- exports store the ZIP in S3 under the tenant prefix; data-subject
-- exports are small enough to ride on the row itself (bounded by the size
-- check below). Expired files are deleted by the daily retention job.
--
-- `compliance.anonymization_run` stages one anonymization: a dry-run
-- preview (counts per entity and field) stored with a content hash and the
-- expected typed confirmation, then an irreversible execute that replaces
-- every `personal_data` value in scope with a type-aware placeholder.
-- `compliance.anonymization_log` audits every execution (who, when, scope,
-- entity, counts, field NAMES — never values) and is append-only: the
-- engine may only select and insert, and a trigger rejects updates and
-- deletes, so the anonymization itself cannot touch its own audit trail.
--
-- Forward-only. Manual rollback: drop tables compliance.export_job,
-- compliance.anonymization_run, compliance.anonymization_log.
set lock_timeout = '5s';

create schema if not exists compliance;

create table compliance.export_job (
  id uuid constraint pk_export_job primary key default core.uuid_v7(),
  tenant_id uuid not null,
  kind text not null
    constraint ck_export_job_kind check (kind in ('full', 'subject')),
  status text not null default 'queued'
    constraint ck_export_job_status check (
      status in ('queued', 'running', 'done', 'failed', 'cancelled', 'expired')
    ),
  requested_by uuid not null,
  params jsonb not null default '{}'
    constraint ck_export_job_params_object check (jsonb_typeof(params) = 'object'),
  total_entities int not null default 0
    constraint ck_export_job_total_entities_nonnegative check (total_entities >= 0),
  done_entities int not null default 0
    constraint ck_export_job_done_entities_nonnegative check (done_entities >= 0),
  row_counts jsonb not null default '{}'
    constraint ck_export_job_row_counts_object check (jsonb_typeof(row_counts) = 'object'),
  manifest jsonb
    constraint ck_export_job_manifest_object check (
      manifest is null or jsonb_typeof(manifest) = 'object'
    ),
  storage_key text,
  result_data bytea
    constraint ck_export_job_result_size
    check (result_data is null or octet_length(result_data) <= 10 * 1024 * 1024),
  result_name text,
  file_size bigint
    constraint ck_export_job_file_size_nonnegative check (file_size is null or file_size >= 0),
  file_sha256 text,
  download_count int not null default 0
    constraint ck_export_job_download_count_nonnegative check (download_count >= 0),
  max_downloads int
    constraint ck_export_job_max_downloads_positive check (max_downloads is null or max_downloads >= 1),
  cancel_requested boolean not null default false,
  error text,
  expires_at timestamptz not null default now() + interval '7 days',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  finished_at timestamptz
);

create index ix_export_job_tenant_status
  on compliance.export_job (tenant_id, status, created_at desc);

create table compliance.anonymization_run (
  id uuid constraint pk_anonymization_run primary key default core.uuid_v7(),
  tenant_id uuid not null,
  requested_by uuid not null,
  scope jsonb not null default '{}'
    constraint ck_anonymization_run_scope_object check (jsonb_typeof(scope) = 'object'),
  preview jsonb
    constraint ck_anonymization_run_preview_object check (
      preview is null or jsonb_typeof(preview) = 'object'
    ),
  preview_hash text,
  confirmation text,
  status text not null default 'preview'
    constraint ck_anonymization_run_status check (
      status in ('preview', 'running', 'done', 'failed', 'cancelled')
    ),
  cancel_requested boolean not null default false,
  result jsonb
    constraint ck_anonymization_run_result_object check (
      result is null or jsonb_typeof(result) = 'object'
    ),
  error text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  expires_at timestamptz not null default now() + interval '30 minutes',
  finished_at timestamptz
);

create index ix_anonymization_run_tenant_status
  on compliance.anonymization_run (tenant_id, status, created_at desc);

create table compliance.anonymization_log (
  id uuid constraint pk_anonymization_log primary key default core.uuid_v7(),
  tenant_id uuid not null,
  run_id uuid not null
    constraint fk_anonymization_log_run
    references compliance.anonymization_run (id) on delete cascade,
  requested_by uuid not null,
  scope jsonb not null default '{}'
    constraint ck_anonymization_log_scope_object check (jsonb_typeof(scope) = 'object'),
  entity_key text not null
    constraint ck_anonymization_log_entity_key_length
    check (char_length(entity_key) between 1 and 300),
  document_id uuid,
  rows_affected int not null default 0
    constraint ck_anonymization_log_rows_nonnegative check (rows_affected >= 0),
  fields text[] not null default '{}',
  created_at timestamptz not null default now()
);

create index ix_anonymization_log_tenant_created
  on compliance.anonymization_log (tenant_id, created_at desc);
create index ix_anonymization_log_run
  on compliance.anonymization_log (run_id);

-- Append-only: the anonymization writes its audit here and can never alter
-- it. Updates and deletes are rejected at the database level, on top of
-- the engine grants below carrying no update/delete.
create or replace function compliance.reject_log_write()
returns trigger language plpgsql as $$
begin
  raise exception 'compliance.anonymization_log is append-only'
    using errcode = 'P0001', hint = 'Anonymization runs append log rows; nothing may change them';
  return null;
end $$;

create trigger anonymization_log_append_only
  before update or delete on compliance.anonymization_log
  for each row execute function compliance.reject_log_write();

-- Tenant-scoped, engine-only: no client role holds any grant, so every
-- read and write goes through the engine after the Tenant Admin check.
alter table compliance.export_job enable row level security;
alter table compliance.export_job force row level security;
drop policy if exists tenant_isolation on compliance.export_job;
create policy tenant_isolation on compliance.export_job
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

alter table compliance.anonymization_run enable row level security;
alter table compliance.anonymization_run force row level security;
drop policy if exists tenant_isolation on compliance.anonymization_run;
create policy tenant_isolation on compliance.anonymization_run
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

alter table compliance.anonymization_log enable row level security;
alter table compliance.anonymization_log force row level security;
drop policy if exists tenant_isolation on compliance.anonymization_log;
create policy tenant_isolation on compliance.anonymization_log
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

grant usage on schema compliance to erp_engine;
grant select, insert, update, delete
  on compliance.export_job, compliance.anonymization_run to erp_engine;
-- Append-only: no update/delete grant, so even the engine cannot rewrite
-- its own audit trail (the trigger above is the backstop).
grant select, insert on compliance.anonymization_log to erp_engine;
revoke all on compliance.export_job, compliance.anonymization_run,
  compliance.anonymization_log from public, anon, authenticated;
revoke all on function compliance.reject_log_write() from public, anon, authenticated;
