-- Saved reports, dashboards and report runs (issue #53, ARCHITECTURE.md §18).
--
-- Strict absence: everything the optional `reporting` module needs lives
-- here in its own migration under schema `reporting` — never in the
-- platform migrations. A build without this module has none of these
-- tables, and `minimal` must show no trace of them.
--
-- `reporting.report` is tenant-owned and shareable through the existing
-- sharing model (`core.document_share` on `reporting.Report` rows): kind
-- `builder` (no-code definition compiled through the generic list path)
-- or `query` (a pointer at a module YAML report in
-- `metadata/reports/*.yaml`, never tenant SQL). A report never carries
-- its own access rules: everything it returns is what the CALLER may
-- read (record rules, permission levels and hidden fields apply at run
-- time exactly as in the list view).
--
-- `reporting.dashboard` holds a layout of widgets (number cards and
-- charts via Recharts) bound to saved reports; widgets render from live
-- report runs with the viewer's permissions.
--
-- `reporting.report_run` is the job record for long reports and exports
-- (CSV, XLSX; PDF delegates to the printing feature): the API creates a
-- row, the worker (or the inline path for small results) renders the
-- file into S3-compatible storage under the tenant prefix, and the row
-- serves status plus a short-lived download link. Result bytes never
-- live on the row: only the storage key does.
--
-- Forward-only: created through core.create_entity_table so standard
-- columns, indexes, grants and the audit trigger stay consistent.
set lock_timeout = '5s';

create schema if not exists reporting;

-- One saved report: title, owning entity, kind, definition or query
-- pointer, and who may see it in the list (`allowed_roles` narrows the
-- report's own visibility; it never widens row visibility).
select core.create_entity_table('reporting', 'report', false);

alter table reporting.report
  add column title text not null
    constraint ck_report_title_length
    check (char_length(title) between 1 and 200),
  add column kind text not null default 'builder'
    constraint ck_report_kind check (kind in ('builder', 'query')),
  add column entity_key text not null
    constraint ck_report_entity_key_length
    check (char_length(entity_key) between 1 and 300),
  add column query_name text
    constraint ck_report_query_name_length
    check (query_name is null or char_length(query_name) between 1 and 300),
  add column definition jsonb not null default '{}'
    constraint ck_report_definition_object check (jsonb_typeof(definition) = 'object'),
  add column allowed_roles jsonb not null default '[]'
    constraint ck_report_allowed_roles_array check (jsonb_typeof(allowed_roles) = 'array');

-- Query reports must name their YAML report; builder reports must not.
alter table reporting.report
  add constraint ck_report_kind_pointer
  check (
    (kind = 'query' and query_name is not null)
    or (kind = 'builder' and query_name is null)
  );

create unique index if not exists uq_report_tenant_id_title
  on reporting.report (tenant_id, title)
  where deleted_at is null;

create index if not exists ix_report_tenant_id_entity_key
  on reporting.report (tenant_id, entity_key)
  where deleted_at is null;

-- One dashboard: title plus the widget layout (validated in the API;
-- stored as JSON so grid edits never need a migration).
select core.create_entity_table('reporting', 'dashboard', false);

alter table reporting.dashboard
  add column title text not null
    constraint ck_dashboard_title_length
    check (char_length(title) between 1 and 200),
  add column layout jsonb not null default '{"widgets": []}'
    constraint ck_dashboard_layout_object check (jsonb_typeof(layout) = 'object'),
  add column allowed_roles jsonb not null default '[]'
    constraint ck_dashboard_allowed_roles_array check (jsonb_typeof(allowed_roles) = 'array');

create unique index if not exists uq_dashboard_tenant_id_title
  on reporting.dashboard (tenant_id, title)
  where deleted_at is null;

-- One long report or export run: what was requested, its status, and
-- where the finished file lives (S3 key under the tenant prefix).
select core.create_entity_table('reporting', 'report_run', false);

alter table reporting.report_run
  add column report_id uuid,
  add constraint fk_report_run_report_id foreign key (tenant_id, report_id)
    references reporting.report (tenant_id, id) on delete set null (report_id),
  add column query_name text
    constraint ck_report_run_query_name_length
    check (query_name is null or char_length(query_name) between 1 and 300),
  add column entity_key text not null default ''
    constraint ck_report_run_entity_key_length
    check (char_length(entity_key) between 1 and 300),
  add column kind text not null default 'run'
    constraint ck_report_run_kind check (kind in ('run', 'export')),
  add column format text not null default 'csv'
    constraint ck_report_run_format check (format in ('csv', 'xlsx', 'pdf')),
  add column status text not null default 'pending'
    constraint ck_report_run_status
    check (status in ('pending', 'running', 'done', 'failed', 'expired')),
  add column requested_by uuid,
  add column roles jsonb not null default '[]'
    constraint ck_report_run_roles_array check (jsonb_typeof(roles) = 'array'),
  add column params jsonb not null default '{}'
    constraint ck_report_run_params_object check (jsonb_typeof(params) = 'object'),
  add column definition jsonb not null default '{}'
    constraint ck_report_run_definition_object check (jsonb_typeof(definition) = 'object'),
  add column result_key text
    constraint ck_report_run_result_key_length
    check (result_key is null or char_length(result_key) between 1 and 500),
  add column result_size integer
    constraint ck_report_run_result_size check (result_size is null or result_size >= 0),
  add column total_rows integer not null default 0
    constraint ck_report_run_total_rows check (total_rows >= 0),
  add column error text,
  add column expires_at timestamptz not null default now() + interval '7 days',
  add column finished_at timestamptz;

-- An export names either a saved report or an ad-hoc definition, never
-- neither and never a confusing both.
alter table reporting.report_run
  add constraint ck_report_run_target
  check (
    (report_id is not null and query_name is null)
    or (report_id is null and query_name is not null)
    or (report_id is null and query_name is null and jsonb_typeof(definition) = 'object'
        and definition != '{}'::jsonb)
  );

create index if not exists ix_report_run_tenant_id_status
  on reporting.report_run (tenant_id, status);

create index if not exists ix_report_run_tenant_id_created_at
  on reporting.report_run (tenant_id, created_at desc);
