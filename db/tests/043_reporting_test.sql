-- pgTAP: saved reports, dashboards and report runs (issue #53).
-- The tables are tenant-scoped infrastructure: engine-only access, forced
-- RLS, no client-role grants, the kind/status allowlists, and the run
-- target rule. Scratch schema is t43 (created below; the name MUST match
-- the file number). Run with `erp db test`.
begin;
select plan(21);

create schema if not exists t43;

select has_schema('reporting', 'reporting schema exists');
select has_table('reporting', 'report', 'report exists');
select has_table('reporting', 'dashboard', 'dashboard exists');
select has_table('reporting', 'report_run', 'report_run exists');

select has_pk('reporting', 'report', 'report has a surrogate key');
select col_not_null('reporting', 'report', 'tenant_id', 'report tenant_id is not null');
select col_not_null('reporting', 'report', 'title', 'report title is not null');


select table_privs_are('reporting', 'report', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine owns report');
select table_privs_are('reporting', 'report_run', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine owns report_run');
select ok(not has_table_privilege('public', 'reporting.report',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on report');
select ok(not has_table_privilege('public', 'reporting.report_run',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on report_run');
select table_privs_are('reporting', 'dashboard', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine owns dashboard');
select ok(not has_table_privilege('public', 'reporting.dashboard',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on dashboard');

-- Kind, status and the pointer rule accept only the documented values.
select throws_ok(
  $$ insert into reporting.report (tenant_id, name, title, kind, entity_key, query_name)
     values ('00000000-0000-0000-0000-000000000000', 'RPT-Q', 'Q', 'query', 't.Widget', null) $$,
  '23514'::char(5), null::text, 'query reports must name their query report');
select throws_ok(
  $$ insert into reporting.report (tenant_id, name, title, kind, entity_key, query_name)
     values ('00000000-0000-0000-0000-000000000000', 'RPT-B', 'B', 'builder', 't.Widget', 'x.y') $$,
  '23514'::char(5), null::text, 'builder reports must not name a query report');
select throws_ok(
  $$ insert into reporting.report (tenant_id, name, title, kind, entity_key)
     values ('00000000-0000-0000-0000-000000000000', 'RPT-X', 'X', 'script', 't.Widget') $$,
  '23514'::char(5), null::text, 'report rejects unknown kinds');
select throws_ok(
  $$ insert into reporting.report_run (tenant_id, name, status)
     values ('00000000-0000-0000-0000-000000000000', 'RPTR-X', 'sideways') $$,
  '23514'::char(5), null::text, 'report_run rejects unknown statuses');

-- Engine writes (grants and constraints; tenant scoping is the engine's job).
grant usage on schema extensions to erp_engine;
set local role erp_engine;
insert into reporting.report (tenant_id, name, title, kind, entity_key, definition)
  values ('43434343-4343-4343-4343-434343434343', 'RPT-T43', 'T43 widgets', 'builder', 't43.Widget', '{}');
insert into reporting.report_run (tenant_id, name, entity_key, kind, format, report_id, definition)
  select '43434343-4343-4343-4343-434343434343', 'RPTR-T43', 't43.Widget', 'run', 'csv', id, '{}'
    from reporting.report where tenant_id = '43434343-4343-4343-4343-434343434343';
insert into reporting.dashboard (tenant_id, name, title, layout)
  values ('43434343-4343-4343-4343-434343434343', 'DSH-T43', 'T43 boards', '{"widgets": []}');
-- Titles are unique per tenant (the duplicate errors, it does not merge).
select throws_ok(
  $$ insert into reporting.report (tenant_id, name, title, kind, entity_key, definition)
     values ('43434343-4343-4343-4343-434343434343', 'RPT-T43-2', 'T43 widgets', 'builder', 't43.Widget', '{}') $$,
  '23505'::char(5), null::text, 'report titles are unique per tenant');

-- A run never names both a saved report and a query report
-- (ck_report_run_target).
select throws_ok(
  $$ insert into reporting.report_run (tenant_id, name, entity_key, report_id, query_name)
     select '43434343-4343-4343-4343-434343434343', 'RPTR-X', 't.Widget', id, 'q'
       from reporting.report where tenant_id = '43434343-4343-4343-4343-434343434343' $$,
  '23514'::char(5), null::text, 'report_run refuses a doubly-targeted run');

-- Deleting a referenced report tombstones its runs (neither pointer
-- set) instead of cascading: history survives, the worker reads the
-- row as failed.
reset role;
delete from reporting.report
  where tenant_id = '43434343-4343-4343-4343-434343434343';
select is(
  (select count(*)::int from reporting.report_run),
  1, 'deleting the report tombstones the run instead of cascading');
select is(
  (select report_id from reporting.report_run),
  null, 'tombstoned run keeps history with a null report_id');

select * from finish();
rollback;
