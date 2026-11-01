-- pgTAP: import_export transfer jobs (issues #52, #223).
-- The job table is tenant-scoped infrastructure: engine-only access, forced
-- RLS, no client-role grants, size caps on the stored payloads.
begin;
select plan(14);

select has_table('import_export', 'transfer_job', 'transfer_job exists');
select has_pk('import_export', 'transfer_job', 'transfer_job has a surrogate key');

select col_not_null('import_export', 'transfer_job', 'tenant_id', 'tenant_id is not null');
select col_not_null('import_export', 'transfer_job', 'kind', 'kind is not null');
select col_not_null('import_export', 'transfer_job', 'requested_by', 'requested_by is not null');

select is(
  (select relrowsecurity and relforcerowsecurity from pg_class
    where oid = 'import_export.transfer_job'::regclass),
  true, 'transfer_job has RLS enabled and forced');

select table_privs_are('import_export', 'transfer_job', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine owns transfer_job');
select table_privs_are('import_export', 'transfer_job', 'erp_worker',
  array[]::text[], 'worker has no privileges on transfer_job');
select table_privs_are('import_export', 'transfer_job', 'anon',
  array[]::text[], 'anon has no privileges on transfer_job');
select table_privs_are('import_export', 'transfer_job', 'authenticated',
  array[]::text[], 'authenticated has no privileges on transfer_job');

-- Kind and status accept only the documented values.
select throws_ok(
  $$ insert into import_export.transfer_job (tenant_id, kind, entity_key, requested_by)
     values ('00000000-0000-0000-0000-000000000000', 'sideways', 't99.Widget',
             '00000000-0000-0000-0000-000000000000') $$,
  '23514'::char(5), null::text, 'transfer_job rejects unknown kinds');
select throws_ok(
  $$ insert into import_export.transfer_job (tenant_id, kind, entity_key, requested_by, status)
     values ('00000000-0000-0000-0000-000000000000', 'import', 't99.Widget',
             '00000000-0000-0000-0000-000000000000', 'sideways') $$,
  '23514'::char(5), null::text, 'transfer_job rejects unknown statuses');

-- Tenant isolation: a row written for one tenant is invisible to another.
-- (Runs as erp_engine with the tenant setting, like the request path.)
-- pgTAP helpers run as the current role, so erp_engine needs usage first.
grant usage on schema extensions to erp_engine;
set local role erp_engine;
select set_config('app.tenant_id', '11111111-1111-1111-1111-111111111111', true);
insert into import_export.transfer_job (tenant_id, kind, entity_key, requested_by)
  values ('11111111-1111-1111-1111-111111111111', 'export', 't99.Widget',
          '22222222-2222-2222-2222-222222222222');
select is(
  (select count(*)::int from import_export.transfer_job),
  1, 'own tenant row is visible with app.tenant_id set');
select set_config('app.tenant_id', '', true);
select is(
  (select count(*)::int from import_export.transfer_job),
  0, 'transfer_job rows are invisible without app.tenant_id set');

select * from finish();
rollback;
