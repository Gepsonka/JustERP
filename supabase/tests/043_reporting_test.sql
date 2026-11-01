-- pgTAP: saved reports, dashboards and report runs (issue #53).
-- The tables are tenant-scoped infrastructure: engine-only access, forced
-- RLS, no client-role grants, the kind/status allowlists, and the run
-- target rule (exactly one of report/definition). Scratch schema is t43
-- (the schema name MUST match the file number). Run with `supabase test db`.
begin;
select plan(21);

select has_schema('reporting', 'reporting schema exists');
select has_table('reporting', 'report', 'report exists');
select has_table('reporting', 'dashboard', 'dashboard exists');
select has_table('reporting', 'report_run', 'report_run exists');

select has_pk('reporting', 'report', 'report has a surrogate key');
select col_not_null('reporting', 'report', 'tenant_id', 'report tenant_id is not null');
select col_not_null('reporting', 'report', 'title', 'report title is not null');

select is(
  (select relrowsecurity and relforcerowsecurity from pg_class
    where oid = 'reporting.report'::regclass),
  true, 'report has RLS enabled and forced');
select is(
  (select relrowsecurity and relforcerowsecurity from pg_class
    where oid = 'reporting.report_run'::regclass),
  true, 'report_run has RLS enabled and forced');

select table_privs_are('reporting', 'report', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine owns report');
select table_privs_are('reporting', 'report_run', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine owns report_run');
select table_privs_are('reporting', 'report', 'anon',
  array[]::text[], 'anon has no privileges on report');
select table_privs_are('reporting', 'report_run', 'authenticated',
  array[]::text[], 'authenticated has no privileges on report_run');

-- Kind and status accept only the documented values.
select throws_ok(
  $$ insert into reporting.report (tenant_id, name, title, kind, entity_key)
     values ('00000000-0000-0000-0000-000000000000', 'RPT-X', 'X', 'script', 't.Widget') $$,
  '23514'::char(5), null::text, 'report rejects unknown kinds');
select throws_ok(
  $$ insert into reporting.report_run (tenant_id, name, status)
     values ('00000000-0000-0000-0000-000000000000', 'RPTR-X', 'sideways') $$,
  '23514'::char(5), null::text, 'report_run rejects unknown statuses');

-- A run names exactly one target (saved report, query report, or ad-hoc
-- definition): zero or two targets are refused by ck_report_run_target.
select throws_ok(
  $$ insert into reporting.report_run (tenant_id, name, entity_key)
     values ('00000000-0000-0000-0000-000000000000', 'RPTR-X', 't.Widget') $$,
  '23514'::char(5), null::text, 'report_run refuses a targetless run');

-- Tenant isolation: a row written for one tenant is invisible to another.
-- (Runs as erp_engine with the tenant setting, like the request path.)
grant usage on schema extensions to erp_engine;
set local role erp_engine;
select set_config('app.tenant_id', '43434343-4343-4343-4343-434343434343', true);
insert into reporting.report (tenant_id, name, title, kind, entity_key, definition)
  values ('43434343-4343-4343-4343-434343434343', 'RPT-T43', 'T43 widgets', 'builder', 't43.Widget', '{}');
insert into reporting.report_run (tenant_id, name, entity_key, kind, format, report_id, definition)
  select '43434343-4343-4343-4343-434343434343', 'RPTR-T43', 't43.Widget', 'run', 'csv', id, '{}'
    from reporting.report where tenant_id = '43434343-4343-4343-4343-434343434343';
select is(
  (select count(*)::int from reporting.report),
  1, 'own tenant report is visible with app.tenant_id set');
select is(
  (select count(*)::int from reporting.report_run),
  1, 'own tenant run is visible with app.tenant_id set');
select set_config('app.tenant_id', '99999999-9999-9999-9999-999999999999', true);
select is(
  (select count(*)::int from reporting.report),
  0, 'report rows are invisible to another tenant');
select is(
  (select count(*)::int from reporting.report_run),
  0, 'report_run rows are invisible to another tenant');
select set_config('app.tenant_id', '', true);
select is(
  (select count(*)::int from reporting.report),
  0, 'report rows are invisible without app.tenant_id set');

select * from finish();
rollback;
