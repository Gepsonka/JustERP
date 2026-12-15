-- pgTAP: core.attachment table (migration 0027, issue #34).
-- Tenant-scoped with forced RLS, engine-only grants, lifecycle status
-- constraint. Uses throwaway tenants; rolled back at the end so the
-- shared database stays clean.
begin;
select plan(13);

select has_table('core', 'attachment', 'core.attachment exists');
select columns_are('core', 'attachment',
  array['id', 'tenant_id', 'parent_entity', 'parent_id', 'field_name',
        'storage_key', 'filename', 'content_type', 'size_bytes',
        'checksum_sha256', 'status', 'uploaded_by', 'created_at',
        'attached_at', 'deleted_at'],
  'columns match the contract');
select policies_are('core', 'attachment', array['tenant_isolation'],
  'attachment has the tenant_isolation policy');
select table_privs_are('core', 'attachment', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine has full DML');
select table_privs_are('core', 'attachment', 'authenticated', array[]::text[],
  'authenticated has no privileges');
select table_privs_are('core', 'attachment', 'anon', array[]::text[],
  'anon has no privileges');

-- Lifecycle constraint
select throws_ok(
  $$insert into core.attachment
      (tenant_id, parent_entity, parent_id, storage_key, filename,
       content_type, size_bytes, status)
    values ('a0a0a0a0-0000-4000-8000-000000000034', 't99.Widget',
      'b0b0b0b0-0000-4000-8000-000000000034', 't/x', 'x.bin',
      'application/octet-stream', 3, 'lost')$$,
  '23514', null::text, 'unknown status is rejected');

select throws_ok(
  $$insert into core.attachment
      (tenant_id, parent_entity, parent_id, storage_key, filename,
       content_type, size_bytes)
    values ('a0a0a0a0-0000-4000-8000-000000000034', 't99.Widget',
      'b0b0b0b0-0000-4000-8000-000000000034', 't/x', 'x.bin',
      'application/octet-stream', -1)$$,
  '23514', null::text, 'negative size is rejected');

-- Tenant isolation as the engine role
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', 'a0a0a0a0-0000-4000-8000-000000000034', true);
insert into core.attachment
  (tenant_id, parent_entity, parent_id, storage_key, filename,
   content_type, size_bytes, status)
values ('a0a0a0a0-0000-4000-8000-000000000034', 't99.Widget',
  'b0b0b0b0-0000-4000-8000-000000000034', 't/a0a0/file-a', 'a.bin',
  'application/octet-stream', 3, 'attached');
select throws_ok(
  $$insert into core.attachment
      (tenant_id, parent_entity, parent_id, storage_key, filename,
       content_type, size_bytes, status)
    values ('c0c0c0c0-0000-4000-8000-000000000034', 't99.Widget',
      'b0b0b0b0-0000-4000-8000-000000000034', 't/c0c0/file-b', 'b.bin',
      'application/octet-stream', 3, 'attached')$$,
  '42501'::char(5), null::text, 'engine cannot write another tenant''s file');
select is((select count(*) from core.attachment)::int, 1,
  'engine sees only its own tenant''s file');
select is((select filename from core.attachment)::text, 'a.bin',
  'the visible row is the own-tenant one');
select set_config('app.tenant_id', 'c0c0c0c0-0000-4000-8000-000000000034', true);
select is((select count(*) from core.attachment)::int, 0,
  'the other tenant sees none of the first tenant''s files');
select set_config('app.tenant_id', '', true);
select is((select count(*) from core.attachment)::int, 0,
  'no tenant context sees no files');
reset role;

select * from finish();
rollback;
