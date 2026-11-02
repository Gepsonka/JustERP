-- pgTAP: monthly partitioning + retention for audit.change_log (issue #28,
-- ARCHITECTURE.md §19). Runs in a rolled-back transaction: partitions and
-- rows created here never reach the shared database.
begin;
select plan(48);

-- Partitioned parent -------------------------------------------------------
select is(
  (select partstrat from pg_partitioned_table
    where partrelid = 'audit.change_log'::regclass),
  'r', 'change_log is range-partitioned');

select ok(
  (select exists(
     select 1 from pg_class c
     join pg_inherits i on i.inhrelid = c.oid
     where i.inhparent = 'audit.change_log'::regclass
       and c.relname = 'change_log_' || to_char(date_trunc('month', now()), 'YYYY_MM'))),
  'current-month partition exists');

select ok(
  (select exists(
     select 1 from pg_class c
     join pg_inherits i on i.inhrelid = c.oid
     where i.inhparent = 'audit.change_log'::regclass
       and pg_get_expr(c.relpartbound, c.oid) = 'DEFAULT')),
  'default partition exists so no insert can fail');

-- Primary key must include the partition key --------------------------------
select is(
  (select string_agg(a.attname, ',' order by k.ord)
     from pg_index x
     join lateral unnest(x.indkey) with ordinality as k(attnum, ord) on true
     join pg_attribute a on a.attrelid = x.indrelid and a.attnum = k.attnum
    where x.indrelid = 'audit.change_log'::regclass and x.indisprimary),
  'id,created_at', 'primary key is (id, created_at)');

select has_index('audit', 'change_log', 'ix_change_log_tenant_doc',
  'tenant/document lookup index kept');
select has_index('audit', 'change_log', 'ix_change_log_timeline',
  'timeline access-path index exists');

-- RLS + grants ---------------------------------------------------------------
select is(
  (select relrowsecurity and relforcerowsecurity from pg_class
    where oid = 'audit.change_log'::regclass),
  true, 'change_log has RLS enabled and forced');
select policies_are('audit', 'change_log', array['tenant_isolation'], 'tenant_isolation policy kept');

-- UPDATE serves the anonymization scrub of superseded personal values
-- (issue #71, platform migration 0058): the diff column only, gated by a
-- trigger that additionally requires the anonymization setting. The grant
-- is column-level on purpose, so the table-level pin lists only
-- SELECT and INSERT while the column pin carries the UPDATE.
select table_privs_are('audit', 'change_log', 'erp_engine',
  array['SELECT', 'INSERT'], 'engine keeps select+insert on change_log');
select column_privs_are('audit', 'change_log', 'diff', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE'], 'engine keeps update on the diff column only');
-- Pin the full set of updatable columns: UPDATE must be exactly
-- {diff}, so a future `grant update (actor, action)` fails here.
select is(
  (select coalesce(array_agg(privs.column_name::text order by privs.column_name::text), '{}')
     from (select distinct column_name
             from information_schema.column_privileges
            where grantee = 'erp_engine' and table_schema = 'audit'
              and table_name = 'change_log' and privilege_type = 'UPDATE') privs),
  array['diff'], 'engine UPDATE on change_log is exactly the diff column');
select has_trigger('audit', 'change_log', 'change_log_scrub_guard',
  'change_log carries the scrub guard');
select table_privs_are('audit', 'change_log', 'erp_worker',
  array[]::text[], 'worker has no privileges on change_log');
select table_privs_are('audit', 'change_log', 'anon',
  array[]::text[], 'anon has no privileges on change_log');
select table_privs_are('audit', 'change_log', 'authenticated',
  array[]::text[], 'authenticated has no privileges on change_log');

-- Maintenance functions ------------------------------------------------------
select has_function('audit', 'ensure_partitions', array['integer'],
  'ensure_partitions exists');
select has_function('audit', 'drop_expired_partitions', array['integer'],
  'drop_expired_partitions exists');

select is(
  (select prosecdef from pg_proc
    where oid = 'audit.ensure_partitions(int)'::regprocedure),
  true, 'ensure_partitions is security definer');
select is(
  (select prosecdef from pg_proc
    where oid = 'audit.drop_expired_partitions(int)'::regprocedure),
  true, 'drop_expired_partitions is security definer');

select function_privs_are('audit', 'ensure_partitions', array['integer'], 'erp_worker',
  array['EXECUTE'], 'worker can run ensure_partitions');
select function_privs_are('audit', 'drop_expired_partitions', array['integer'], 'erp_worker',
  array['EXECUTE'], 'worker can run drop_expired_partitions');
-- The engine (request path) must stay append-only on the audit log: it
-- has SELECT + INSERT on change_log but may never run the SECURITY
-- DEFINER partition functions, which could detach and drop history.
-- Only the worker role (which the maintenance job connects as) may.
select function_privs_are('audit', 'ensure_partitions', array['integer'], 'erp_engine',
  array[]::text[], 'engine cannot run ensure_partitions');
select function_privs_are('audit', 'drop_expired_partitions', array['integer'], 'erp_engine',
  array[]::text[], 'engine cannot run drop_expired_partitions');
select function_privs_are('audit', 'ensure_partitions', array['integer'], 'anon',
  array[]::text[], 'anon cannot run ensure_partitions');
select function_privs_are('audit', 'drop_expired_partitions', array['integer'], 'authenticated',
  array[]::text[], 'authenticated cannot run drop_expired_partitions');
select ok(
  (select has_schema_privilege('erp_worker', 'audit', 'USAGE')),
  'worker has usage on the audit schema (needed to resolve the function names)');
select function_privs_are('audit', 'ensure_partitions', array['integer'], 'public',
  array[]::text[], 'ensure_partitions revoked from public');
select function_privs_are('audit', 'drop_expired_partitions', array['integer'], 'public',
  array[]::text[], 'drop_expired_partitions revoked from public');

-- ensure_partitions is idempotent: a second call creates nothing --------------
select is(
  (select audit.ensure_partitions(1)),
  '{}'::text[], 'ensure_partitions finds current+next already present');

-- drop_expired_partitions: retention 0/NULL keeps everything ------------------
select is(
  (select audit.drop_expired_partitions(0)),
  '{}'::text[], 'retention 0 keeps everything');
select is(
  (select audit.drop_expired_partitions(null)),
  '{}'::text[], 'retention NULL keeps everything');

-- retention drops only whole old partitions, never the current one -----------
select lives_ok(
  $$create table audit.change_log_1999_01
      partition of audit.change_log for values from ('1999-01-01') to ('1999-02-01')$$,
  'can stage an expired partition');
select lives_ok(
  $$create table audit.change_log_1999_02
      partition of audit.change_log for values from ('1999-02-01') to ('1999-03-01')$$,
  'can stage a second expired partition');

-- Only the staged 1999 partitions are asserted: on a database created in an earlier month the previous
-- month's partition has expired by now as well (retention 1 keeps the current month only).
select is(
  (select array_agg(p order by p) from unnest(audit.drop_expired_partitions(1)) as p
    where p like 'change_log_1999_%'),
  array['change_log_1999_01', 'change_log_1999_02'],
  'retention 1 drops both expired partitions');
select is(
  (select count(*)::int from pg_class
    where relname in ('change_log_1999_01', 'change_log_1999_02')),
  0, 'expired partitions are really gone');
select ok(
  (select exists(
     select 1 from pg_class c
     join pg_inherits i on i.inhrelid = c.oid
     where i.inhparent = 'audit.change_log'::regclass
       and c.relname = 'change_log_' || to_char(date_trunc('month', now()), 'YYYY_MM'))),
  'retention never drops the current partition');
select ok(
  (select exists(
     select 1 from pg_class c
     join pg_inherits i on i.inhrelid = c.oid
     where i.inhparent = 'audit.change_log'::regclass
       and pg_get_expr(c.relpartbound, c.oid) = 'DEFAULT')),
  'retention never drops the default partition');

-- Rows route to the right partition, far-future rows to default --------------
select set_config('app.tenant_id', 'aaaaaaaa-0000-0000-0000-000000000001', true);
select lives_ok(
  $$insert into audit.change_log (id, tenant_id, entity, document_id, action, diff)
     values (core.uuid_v7(), 'aaaaaaaa-0000-0000-0000-000000000001',
             't.t', 'bbbbbbbb-0000-0000-0000-000000000002', 'insert', '{}')$$,
  'can insert a current audit row');
select is(
  (select count(*)::int from audit.change_log
    where tenant_id = 'aaaaaaaa-0000-0000-0000-000000000001'
      and tableoid = ('audit.change_log_' || to_char(date_trunc('month', now()), 'YYYY_MM'))::regclass),
  1, 'current row lands in the current-month partition');
select lives_ok(
  $$insert into audit.change_log (id, tenant_id, entity, document_id, action, diff, created_at)
     values (core.uuid_v7(), 'aaaaaaaa-0000-0000-0000-000000000001',
             't.t', 'bbbbbbbb-0000-0000-0000-000000000002', 'insert', '{}', now() + interval '20 years')$$,
  'can insert a far-future audit row');
select is(
  (select count(*)::int from audit.change_log
    where tenant_id = 'aaaaaaaa-0000-0000-0000-000000000001'
      and tableoid = 'audit.change_log_default'::regclass),
  1, 'far-future row lands in the default partition');

-- Permission/membership triggers ------------------------------------------------
select has_trigger('core', 'role', 'audit_change', 'role changes are audited');
select has_trigger('core', 'user_role', 'audit_change', 'membership changes are audited');
select has_trigger('meta', 'permission', 'audit_change', 'permission changes are audited');
select has_trigger('meta', 'record_rule', 'audit_change', 'record-rule changes are audited');
select has_trigger('meta', 'customization', 'audit_change', 'tenant customizations are audited');

-- A tenant-less catalog write without tenant context breaks nothing -----------
-- (clear the tenant set by the routing tests above first).
select set_config('app.tenant_id', '', true);
select lives_ok(
  $$insert into meta.permission (entity_key, role, permlevel, module, can_read)
     values ('core.Company', 'pgTAP Probe', 0, 'core', true)$$,
  'permission insert without tenant context still works');

-- ... and with a tenant context it leaves an attributed audit row --------------
select set_config('app.tenant_id', 'aaaaaaaa-0000-0000-0000-000000000001', true);
select lives_ok(
  $$insert into meta.permission (entity_key, role, permlevel, module, can_read)
     values ('core.Company', 'pgTAP Probe Two', 0, 'core', true)$$,
  'permission insert with tenant context works');
select is(
  (select count(*)::int from audit.change_log
    where tenant_id = 'aaaaaaaa-0000-0000-0000-000000000001'
      and entity = 'meta.permission'),
  1, 'permission change leaves exactly one attributed audit row');

select * from finish();
rollback;
