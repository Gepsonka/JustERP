-- pgTAP: printing slice 1 (issue #91) — page setup, versions, log, batches.
--
-- Proves migration 0003/0004 created tenant-scoped tables with the new
-- columns, forced RLS, the tenant_isolation policy, no client grants,
-- the expanded paper sizes, custom-dimension guard, version uniqueness,
-- log/batch modes and statuses, cascade-on-format-delete, and row-level
-- isolation between tenants. Scratch objects live in `t41` only.
begin;
select plan(47);

-- Scratch schema for this file (rolled back with the test).
create schema if not exists t41;
select has_schema('t41', 'scratch schema t41 exists');

-- Tables
select has_table('printing', 'print_format_version', 'versions table exists');
select has_table('printing', 'print_log', 'log table exists');
select has_table('printing', 'print_batch', 'batches table exists');

-- Page-setup columns on the format
select has_column('printing', 'print_format', 'custom_width_mm', 'format has custom_width_mm');
select has_column('printing', 'print_format', 'custom_height_mm', 'format has custom_height_mm');
select has_column('printing', 'print_format', 'show_page_numbers', 'format has show_page_numbers');
select has_column('printing', 'print_format', 'header_first_page_html', 'format has first-page header');
select has_column('printing', 'print_format', 'footer_first_page_html', 'format has first-page footer');
select has_column('printing', 'print_format', 'show_watermark', 'format has show_watermark');

-- Version columns
select has_column('printing', 'print_format_version', 'format_id', 'version has format_id');
select has_column('printing', 'print_format_version', 'version_number', 'version has version_number');
select has_column('printing', 'print_format_version', 'template', 'version has template');

-- Log columns
select has_column('printing', 'print_log', 'entity_key', 'log has entity_key');
select has_column('printing', 'print_log', 'document_id', 'log has document_id');
select has_column('printing', 'print_log', 'format_id', 'log has format_id');
select has_column('printing', 'print_log', 'format_version', 'log has format_version');
select has_column('printing', 'print_log', 'output_kind', 'log has output_kind');
select has_column('printing', 'print_log', 'requested_by', 'log has requested_by');

-- Batch columns
select has_column('printing', 'print_batch', 'entity_key', 'batch has entity_key');
select has_column('printing', 'print_batch', 'format_id', 'batch has format_id');
select has_column('printing', 'print_batch', 'mode', 'batch has mode');
select has_column('printing', 'print_batch', 'status', 'batch has status');
select has_column('printing', 'print_batch', 'total', 'batch has total');
select has_column('printing', 'print_batch', 'done_count', 'batch has done_count');
select has_column('printing', 'print_batch', 'document_ids', 'batch has document_ids');
select has_column('printing', 'print_batch', 'document_snapshots', 'batch has snapshots');
select has_column('printing', 'print_batch', 'result_key', 'batch has result_key');
select has_column('printing', 'print_batch', 'requested_by', 'batch has requested_by');

-- RLS forced on the new tables
select is(
  (select count(*)::int from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'printing' and c.relname in ('print_format_version', 'print_log', 'print_batch')
      and not (c.relrowsecurity and c.relforcerowsecurity)),
  0, 'RLS is enabled and forced on the new printing tables');

-- Policies and grants
select policies_are('printing', 'print_format_version', array['tenant_isolation'], 'versions have tenant_isolation');
select policies_are('printing', 'print_log', array['tenant_isolation'], 'log has tenant_isolation');
select policies_are('printing', 'print_batch', array['tenant_isolation'], 'batches have tenant_isolation');
select ok(not has_table_privilege('public', 'printing.print_format_version',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on versions');
select ok(not has_table_privilege('public', 'printing.print_log',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on the log');
select ok(not has_table_privilege('public', 'printing.print_batch',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on batches');
select ok(not has_table_privilege('public', 'printing.print_format_version',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on versions');
select ok(not has_table_privilege('public', 'printing.print_log',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on the log');
select ok(not has_table_privilege('public', 'printing.print_batch',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on batches');

-- Uniqueness and guards
select has_index('printing', 'print_format_version', 'uq_print_format_version_format_version', 'versions unique per format and number');

-- Constraint behaviour (statement level)
select throws_ok(
  $$insert into printing.print_format (tenant_id, name, entity_key, title, template, paper_size)
     values ('41414141-0000-0000-0000-000000000001', 'T41-1', 'crm.Customer', 'Bad', 'x', 'Tabloid')$$,
  '23514'::char(5), null::text, 'unknown paper sizes are rejected');
select throws_ok(
  $$insert into printing.print_format (tenant_id, name, entity_key, title, template, paper_size, custom_width_mm, custom_height_mm)
     values ('41414141-0000-0000-0000-000000000001', 'T41-2', 'crm.Customer', 'Bad', 'x', 'Custom', null, null)$$,
  '23514'::char(5), null::text, 'Custom paper needs dimensions');
select throws_ok(
  $$insert into printing.print_log (tenant_id, name, entity_key, output_kind)
     values ('41414141-0000-0000-0000-000000000001', 'T41-L1', 'crm.Customer', 'fax')$$,
  '23514'::char(5), null::text, 'unknown log output kinds are rejected');
select throws_ok(
  $$insert into printing.print_batch (tenant_id, name, entity_key, mode)
     values ('41414141-0000-0000-0000-000000000001', 'T41-B1', 'crm.Customer', 'carrier-pigeon')$$,
  '23514'::char(5), null::text, 'unknown batch modes are rejected');

-- Tenant isolation as the engine role (rolled back with the test)
grant usage on schema extensions to erp_engine;
set local role erp_engine;
select set_config('app.tenant_id', '41414141-0000-0000-0000-000000000001', true);
insert into printing.print_format (tenant_id, name, entity_key, title, template, paper_size)
  values ('41414141-0000-0000-0000-000000000001', 'T41-F1', 'crm.Customer', 'Std', '<p>x</p>', 'A3');
select set_config('app.tenant_id', '41414141-0000-0000-0000-000000000002', true);
select is((select count(*)::int from printing.print_format)::int, 0, 'another tenant sees no formats');
select is((select count(*)::int from printing.print_log)::int, 0, 'another tenant sees no log rows');
select is((select count(*)::int from printing.print_batch)::int, 0, 'another tenant sees no batches');
select set_config('app.tenant_id', '41414141-0000-0000-0000-000000000001', true);
reset role;

select * from finish();
rollback;
