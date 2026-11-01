-- Import/export transfer jobs (issues #52, #223, ARCHITECTURE.md §9.11).
--
-- Strict absence: everything the optional `import_export` module needs
-- lives here in its own migration under schema `import_export` — never in
-- the platform migrations (0035 was rewritten as a no-op when the feature
-- moved out of the kernel; the project has no release, so no data
-- migration: a build without this module has none of these tables, and a
-- database provisioned before the move keeps the old `core.transfer_job`
-- table as an orphan — reset with `supabase db reset --local`, then
-- `erp modules install --all`).
--
-- Bulk data moves through the single write path, so large files cannot run
-- inside one request transaction. This table is the job record for both
-- directions: the API creates a row, processes the transfer inline for
-- small files (the row is the handoff a worker pickup would claim for
-- large ones), and serves status plus result downloads from it.
--
-- Until attachments (#34) land there is no file store, so the uploaded
-- file (imports) and the generated file (exports, error reports) live on
-- the row itself as bytea, guarded by size caps. Rows expire after
-- ``RESULT_TTL_DAYS`` (default 7) and a cleanup job may delete them.

create schema if not exists import_export;

create table import_export.transfer_job (
  id uuid constraint pk_transfer_job primary key default core.uuid_v7(),
  tenant_id uuid not null,
  kind text not null
    constraint ck_transfer_job_kind check (kind in ('import', 'export')),
  entity_key text not null
    constraint ck_transfer_job_entity_key_length
    check (char_length(entity_key) between 1 and 300),
  status text not null default 'preview'
    constraint ck_transfer_job_status check (
      status in ('preview', 'pending', 'running', 'done', 'failed', 'expired')
    ),
  requested_by uuid not null,
  params jsonb not null default '{}'
    constraint ck_transfer_job_params_object check (jsonb_typeof(params) = 'object'),
  file_name text,
  content_type text,
  file_data bytea
    constraint ck_transfer_job_file_size
    check (file_data is null or octet_length(file_data) <= 10 * 1024 * 1024),
  result_name text,
  result_type text,
  result_data bytea
    constraint ck_transfer_job_result_size
    check (result_data is null or octet_length(result_data) <= 25 * 1024 * 1024),
  total_rows int not null default 0
    constraint ck_transfer_job_total_rows_nonnegative check (total_rows >= 0),
  done_rows int not null default 0
    constraint ck_transfer_job_done_rows_nonnegative check (done_rows >= 0),
  failed_rows int not null default 0
    constraint ck_transfer_job_failed_rows_nonnegative check (failed_rows >= 0),
  summary jsonb not null default '{}'
    constraint ck_transfer_job_summary_object check (jsonb_typeof(summary) = 'object'),
  expires_at timestamptz not null default now() + interval '7 days',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index ix_transfer_job_tenant_id_created_at
  on import_export.transfer_job (tenant_id, created_at desc);
create index ix_transfer_job_tenant_id_status
  on import_export.transfer_job (tenant_id, status);

alter table import_export.transfer_job enable row level security;
alter table import_export.transfer_job force row level security;
drop policy if exists tenant_isolation on import_export.transfer_job;
create policy tenant_isolation on import_export.transfer_job
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
grant select, insert, update, delete on import_export.transfer_job to erp_engine;
revoke all on import_export.transfer_job from public, anon, authenticated;
