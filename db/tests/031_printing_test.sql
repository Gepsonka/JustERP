-- pgTAP: printing formats and jobs (issue #51, ARCHITECTURE.md §20, §22).
--
-- Proves the module migrations created tenant-scoped tables with the
-- business columns, forced RLS, the tenant_isolation policy, no client
-- grants, the uniqueness and check constraints, the idempotency guard,
-- and row-level isolation between tenants. Follows the 030 masterdata
-- suite shape.
begin;
select plan(42);

-- Tables
select has_table('printing', 'print_format', 'printing.print_format exists');
select has_table('printing', 'print_job', 'printing.print_job exists');

-- Print format columns
select has_column('printing', 'print_format', 'entity_key', 'format has entity_key');
select has_column('printing', 'print_format', 'title', 'format has title');
select has_column('printing', 'print_format', 'template', 'format has template');
select has_column('printing', 'print_format', 'header_html', 'format has header_html');
select has_column('printing', 'print_format', 'footer_html', 'format has footer_html');
select has_column('printing', 'print_format', 'paper_size', 'format has paper_size');
select has_column('printing', 'print_format', 'orientation', 'format has orientation');
select has_column('printing', 'print_format', 'margin_top_mm', 'format has margin_top_mm');
select has_column('printing', 'print_format', 'margin_bottom_mm', 'format has margin_bottom_mm');
select has_column('printing', 'print_format', 'margin_left_mm', 'format has margin_left_mm');
select has_column('printing', 'print_format', 'margin_right_mm', 'format has margin_right_mm');
select has_column('printing', 'print_format', 'is_default', 'format has is_default');
select has_column('printing', 'print_format', 'disabled', 'format has disabled');
select has_column('printing', 'print_format', 'is_system', 'format has is_system');
select has_column('printing', 'print_format', 'template_version', 'format has template_version');

-- Print job columns
select has_column('printing', 'print_job', 'format_id', 'job has format_id');
select has_column('printing', 'print_job', 'entity_key', 'job has entity_key');
select has_column('printing', 'print_job', 'document_id', 'job has document_id');
select has_column('printing', 'print_job', 'document_version', 'job has document_version');
select has_column('printing', 'print_job', 'format_version', 'job has format_version');
select has_column('printing', 'print_job', 'document_snapshot', 'job has document_snapshot');
select has_column('printing', 'print_job', 'status', 'job has status');
select has_column('printing', 'print_job', 'requested_by', 'job has requested_by');
select has_column('printing', 'print_job', 'pdf_key', 'job has pdf_key');
select has_column('printing', 'print_job', 'pdf_size', 'job has pdf_size');
select has_column('printing', 'print_job', 'error', 'job has error');
select has_column('printing', 'print_job', 'finished_at', 'job has finished_at');

-- RLS is enabled and forced on every printing table (forced: the table
-- owner is not exempt either).
select is(
  (select count(*)::int from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'printing' and c.relkind = 'r'
      and not (c.relrowsecurity and c.relforcerowsecurity)),
  0, 'RLS is enabled and forced on every printing table');

-- Policies and grants
select policies_are('printing', 'print_format', array['tenant_isolation'], 'format has tenant_isolation policy');
select policies_are('printing', 'print_job', array['tenant_isolation'], 'job has tenant_isolation policy');
select ok(not has_table_privilege('public', 'printing.print_format',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on formats');
select ok(not has_table_privilege('public', 'printing.print_job',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on jobs');
select ok(not has_table_privilege('public', 'printing.print_format',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on formats');
select ok(not has_table_privilege('public', 'printing.print_job',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on jobs');

-- Uniqueness indexes
select has_index('printing', 'print_format', 'uq_print_format_tenant_entity_title', 'format title unique per entity');
select has_index('printing', 'print_job', 'uq_print_job_idempotent', 'job idempotent per document, format and versions');

-- Constraint behaviour (statement level: no engine role needed)
select throws_ok(
  $$insert into printing.print_format (tenant_id, name, entity_key, title, template, paper_size)
     values ('00000000-0000-0000-0000-00000000000a', 'X-1', 'crm.Customer', 'Bad', 'x', 'Tabloid')$$,
  '23514'::char(5), null::text, 'unknown paper sizes are rejected');
select throws_ok(
  $$insert into printing.print_format (tenant_id, name, entity_key, title, template, orientation)
     values ('00000000-0000-0000-0000-00000000000a', 'X-2', 'crm.Customer', 'Bad', 'x', 'diagonal')$$,
  '23514'::char(5), null::text, 'unknown orientations are rejected');

-- Tenant isolation as the engine role (rolled back with the test)
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', '00000000-0000-0000-0000-00000000000a', true);
insert into printing.print_format (tenant_id, name, entity_key, title, template)
  values ('00000000-0000-0000-0000-00000000000a', 'T-1', 'crm.Customer', 'Std', '<p>x</p>');
select throws_ok(
  $$insert into printing.print_format (tenant_id, name, entity_key, title, template)
     values ('00000000-0000-0000-0000-00000000000a', 'T-2', 'crm.Customer', 'Std', '<p>y</p>')$$,
  '23505'::char(5), null::text, 'duplicate format titles are rejected');
select set_config('app.tenant_id', '00000000-0000-0000-0000-00000000000b', true);
select is((select count(*)::int from printing.print_format)::int, 0, 'another tenant sees no formats');
select set_config('app.tenant_id', '00000000-0000-0000-0000-00000000000a', true);
reset role;

select * from finish();
rollback;
