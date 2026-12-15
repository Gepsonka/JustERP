-- Print formats and print jobs (issue #51, ARCHITECTURE.md §17.6, §20).
--
-- `printing.print_format` holds tenant-editable Jinja HTML templates: one
-- row per (entity, title). Module formats ship as data (`is_system`, seeded
-- by `on_install` in `erp_printing.fixtures`) and follow the
-- customization layering rule: a tenant may not delete a module format,
-- only disable it or save an edited copy. `printing.print_job` is the
-- record of one PDF render: the permission-filtered document snapshot is
-- pinned at request time, so the worker renders exactly what the caller
-- was allowed to see, and rows are idempotent per (document, format,
-- document version, template version).
--
-- Forward-only: created through core.create_entity_table so standard
-- columns, indexes, grants and the audit trigger stay consistent.
--
-- Manual rollback: drop table printing.print_job, printing.print_format.
set lock_timeout = '5s';

create schema if not exists printing;

select core.create_entity_table('printing', 'print_format', false);

alter table printing.print_format
  add column entity_key text not null
    constraint ck_print_format_entity_key_length
    check (char_length(entity_key) between 1 and 300),
  add column title text not null
    constraint ck_print_format_title_length
    check (char_length(title) between 1 and 200),
  add column template text not null default ''
    constraint ck_print_format_template_size
    check (octet_length(template) <= 500000),
  add column header_html text not null default ''
    constraint ck_print_format_header_size
    check (octet_length(header_html) <= 100000),
  add column footer_html text not null default ''
    constraint ck_print_format_footer_size
    check (octet_length(footer_html) <= 100000),
  add column paper_size text not null default 'A4'
    constraint ck_print_format_paper_size
    check (paper_size in ('A4', 'A5', 'Letter', 'Legal')),
  add column orientation text not null default 'portrait'
    constraint ck_print_format_orientation
    check (orientation in ('portrait', 'landscape')),
  add column margin_top_mm integer not null default 15
    constraint ck_print_format_margin_top check (margin_top_mm between 0 and 100),
  add column margin_bottom_mm integer not null default 15
    constraint ck_print_format_margin_bottom check (margin_bottom_mm between 0 and 100),
  add column margin_left_mm integer not null default 15
    constraint ck_print_format_margin_left check (margin_left_mm between 0 and 100),
  add column margin_right_mm integer not null default 15
    constraint ck_print_format_margin_right check (margin_right_mm between 0 and 100),
  add column is_default boolean not null default false,
  add column disabled boolean not null default false,
  add column is_system boolean not null default false,
  add column template_version integer not null default 1
    constraint ck_print_format_template_version check (template_version >= 1);

-- One readable title per entity: copies need their own title, and the
-- default lookup is unambiguous.
create unique index if not exists uq_print_format_tenant_entity_title
  on printing.print_format (tenant_id, entity_key, title)
  where deleted_at is null;

create index if not exists ix_print_format_tenant_entity
  on printing.print_format (tenant_id, entity_key)
  where deleted_at is null;

-- One PDF render: the pinned snapshot, its status, and the stored file.
select core.create_entity_table('printing', 'print_job', false);

alter table printing.print_job
  add column format_id uuid not null,
  add constraint fk_print_job_format_id foreign key (tenant_id, format_id)
    references printing.print_format (tenant_id, id),
  add column entity_key text not null
    constraint ck_print_job_entity_key_length
    check (char_length(entity_key) between 1 and 300),
  add column document_id uuid not null,
  add column document_version integer not null default 1
    constraint ck_print_job_document_version check (document_version >= 1),
  add column format_version integer not null default 1
    constraint ck_print_job_format_version check (format_version >= 1),
  add column document_snapshot jsonb not null default '{}'
    constraint ck_print_job_snapshot_object check (jsonb_typeof(document_snapshot) = 'object'),
  add column status text not null default 'queued'
    constraint ck_print_job_status
    check (status in ('queued', 'rendering', 'done', 'failed')),
  add column requested_by uuid,
  add column pdf_key text
    constraint ck_print_job_pdf_key_length
    check (pdf_key is null or char_length(pdf_key) between 1 and 500),
  add column pdf_size integer
    constraint ck_print_job_pdf_size check (pdf_size is null or pdf_size >= 0),
  add column error text,
  add column finished_at timestamptz;

-- Idempotency per (document, format, document version, template
-- version): at most one live row per triple, so a retried render
-- request reuses the queued/running/finished job instead of rendering
-- twice. Failed rows fall outside the index, so a retry after a failure
-- starts a fresh job.
create unique index if not exists uq_print_job_idempotent
  on printing.print_job
    (tenant_id, entity_key, document_id, format_id, document_version, format_version)
  where status in ('queued', 'rendering', 'done') and deleted_at is null;

create index if not exists ix_print_job_tenant_id_status
  on printing.print_job (tenant_id, status);

create index if not exists ix_print_job_tenant_id_format_id
  on printing.print_job (tenant_id, format_id);
