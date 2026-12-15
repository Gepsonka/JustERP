-- pgTAP: import_export transfer jobs (issues #52, #223).
-- The job table is tenant-scoped infrastructure: engine-only access, forced
-- RLS, no client-role grants, size caps on the stored payloads.
begin;
select plan(10);

select has_table('import_export', 'transfer_job', 'transfer_job exists');
select has_pk('import_export', 'transfer_job', 'transfer_job has a surrogate key');

select col_not_null('import_export', 'transfer_job', 'tenant_id', 'tenant_id is not null');
select col_not_null('import_export', 'transfer_job', 'kind', 'kind is not null');
select col_not_null('import_export', 'transfer_job', 'requested_by', 'requested_by is not null');


select table_privs_are('import_export', 'transfer_job', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine owns transfer_job');
select table_privs_are('import_export', 'transfer_job', 'erp_worker',
  array[]::text[], 'worker has no privileges on transfer_job');
select ok(not has_table_privilege('public', 'import_export.transfer_job',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on transfer_job');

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

select * from finish();
rollback;
