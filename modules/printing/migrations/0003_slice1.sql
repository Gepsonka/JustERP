-- Slice 1 (issue #91): page setup, versioning, print log and batch jobs.
--
-- - `printing.print_format`: A3/Custom paper, custom dimensions, page
--   numbers, first-page header/footer variants, watermark opt-out.
-- - `printing.print_format_version`: immutable per-save snapshot of the
--   render-relevant format fields; jobs pin `format_version` to one row.
-- - `printing.print_log`: who printed/emailed which document, with which
--   format+version and output kind (pdf/html).
-- - `printing.print_batch`: batch/list renders (many documents -> one PDF
--   or one PDF per document as ZIP; list views as a table) with progress.
--
-- Forward-only; all statements are idempotent.
set lock_timeout = '5s';

-- Paper sizes: add A3 and Custom (expand, never contract here).
alter table printing.print_format
  drop constraint if exists ck_print_format_paper_size;
alter table printing.print_format
  add constraint ck_print_format_paper_size
  check (paper_size in ('A3', 'A4', 'A5', 'Letter', 'Legal', 'Custom'));

-- Page setup columns on the format.
alter table printing.print_format
  add column if not exists custom_width_mm integer,
  add column if not exists custom_height_mm integer,
  add column if not exists show_page_numbers boolean not null default true,
  add column if not exists header_first_page_html text not null default '',
  add column if not exists footer_first_page_html text not null default '',
  add column if not exists show_watermark boolean not null default true;

alter table printing.print_format
  drop constraint if exists ck_print_format_custom_dims;
alter table printing.print_format
  add constraint ck_print_format_custom_dims
  check (
    (paper_size <> 'Custom')
    or (
      custom_width_mm is not null and custom_height_mm is not null
      and custom_width_mm between 50 and 2000
      and custom_height_mm between 50 and 2000
    )
  );

alter table printing.print_format
  drop constraint if exists ck_print_format_first_page_size;
alter table printing.print_format
  add constraint ck_print_format_first_page_size
  check (
    octet_length(header_first_page_html) <= 100000
    and octet_length(footer_first_page_html) <= 100000
  );

-- Immutable version rows: one per save of a format.
select core.create_entity_table('printing', 'print_format_version', false);

alter table printing.print_format_version
  add column if not exists format_id uuid,
  add column if not exists version_number integer not null default 1
    constraint ck_print_format_version_number check (version_number >= 1),
  add column if not exists entity_key text not null default ''
    constraint ck_print_format_version_entity_key_length
    check (char_length(entity_key) between 1 and 300),
  add column if not exists title text not null default ''
    constraint ck_print_format_version_title_length
    check (char_length(title) between 1 and 200),
  add column if not exists template text not null default ''
    constraint ck_print_format_version_template_size
    check (octet_length(template) <= 500000),
  add column if not exists header_html text not null default '',
  add column if not exists footer_html text not null default '',
  add column if not exists header_first_page_html text not null default '',
  add column if not exists footer_first_page_html text not null default '',
  add column if not exists paper_size text not null default 'A4',
  add column if not exists orientation text not null default 'portrait',
  add column if not exists show_page_numbers boolean not null default true,
  add column if not exists show_watermark boolean not null default true;

do $$
begin
  if not exists (
    select 1 from pg_constraint where conname = 'fk_print_format_version_format_id'
  ) then
    alter table printing.print_format_version
      add constraint fk_print_format_version_format_id
      foreign key (tenant_id, format_id) references printing.print_format (tenant_id, id);
  end if;
end $$;

create unique index if not exists uq_print_format_version_format_version
  on printing.print_format_version (tenant_id, format_id, version_number)
  where deleted_at is null;

create index if not exists ix_print_format_version_lookup
  on printing.print_format_version (tenant_id, format_id, version_number);

-- Print log: who rendered what, with which format+version, as what kind.
select core.create_entity_table('printing', 'print_log', false);

alter table printing.print_log
  add column if not exists entity_key text not null default ''
    constraint ck_print_log_entity_key_length
    check (char_length(entity_key) between 1 and 300),
  add column if not exists document_id uuid,
  add column if not exists format_id uuid,
  add column if not exists format_version integer not null default 1
    constraint ck_print_log_format_version check (format_version >= 1),
  add column if not exists output_kind text not null default 'pdf'
    constraint ck_print_log_output_kind
    check (output_kind in ('pdf', 'html', 'email')),
  add column if not exists requested_by uuid;

create index if not exists ix_print_log_tenant_entity
  on printing.print_log (tenant_id, entity_key)
  where deleted_at is null;

create index if not exists ix_print_log_tenant_requested
  on printing.print_log (tenant_id, requested_by)
  where deleted_at is null;

-- Batch/list jobs: many documents into one PDF, one PDF per document as
-- a ZIP, or a list view as a table. Snapshots are pinned at request time
-- (permission-filtered), so the worker renders exactly what the caller
-- saw; the worker advances `done_count` in chunks with bounded memory.
select core.create_entity_table('printing', 'print_batch', false);

alter table printing.print_batch
  add column if not exists entity_key text not null default ''
    constraint ck_print_batch_entity_key_length
    check (char_length(entity_key) between 1 and 300),
  add column if not exists format_id uuid,
  add column if not exists format_version integer not null default 1
    constraint ck_print_batch_format_version check (format_version >= 1),
  add column if not exists mode text not null default 'combined'
    constraint ck_print_batch_mode
    check (mode in ('combined', 'zip', 'list')),
  add column if not exists status text not null default 'queued'
    constraint ck_print_batch_status
    check (status in ('queued', 'rendering', 'done', 'failed')),
  add column if not exists total integer not null default 0
    constraint ck_print_batch_total check (total >= 0),
  add column if not exists done_count integer not null default 0
    constraint ck_print_batch_done_count check (done_count >= 0),
  add column if not exists document_ids uuid[] not null default '{}',
  add column if not exists list_params jsonb not null default '{}'
    constraint ck_print_batch_list_params_object
    check (jsonb_typeof(list_params) = 'object'),
  add column if not exists document_snapshots jsonb not null default '[]'
    constraint ck_print_batch_snapshots_array
    check (jsonb_typeof(document_snapshots) = 'array'),
  add column if not exists list_columns jsonb not null default '[]'
    constraint ck_print_batch_list_columns_array
    check (jsonb_typeof(list_columns) = 'array'),
  add column if not exists result_key text
    constraint ck_print_batch_result_key_length
    check (result_key is null or char_length(result_key) between 1 and 500),
  add column if not exists result_size integer
    constraint ck_print_batch_result_size check (result_size is null or result_size >= 0),
  add column if not exists result_mime text
    constraint ck_print_batch_result_mime_length
    check (result_mime is null or char_length(result_mime) between 1 and 100),
  add column if not exists error text,
  add column if not exists finished_at timestamptz,
  add column if not exists requested_by uuid;

do $$
begin
  if not exists (
    select 1 from pg_constraint where conname = 'fk_print_batch_format_id'
  ) then
    alter table printing.print_batch
      add constraint fk_print_batch_format_id
      foreign key (tenant_id, format_id) references printing.print_format (tenant_id, id);
  end if;
end $$;

create index if not exists ix_print_batch_tenant_status
  on printing.print_batch (tenant_id, status)
  where deleted_at is null;
