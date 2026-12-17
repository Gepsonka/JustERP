-- pgTAP: monthly partitioning for audit.change_log (issue #28, ARCHITECTURE.md
-- §19). Creating and dropping partitions is the worker's Python job and
-- writing and guarding the rows the engine's hooks (issue #357); this pins
-- the storage. Runs in a rolled-back transaction: rows created here never
-- reach the shared database.
begin;
select plan(21);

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

-- Grants ---------------------------------------------------------------

-- UPDATE serves the anonymization scrub of superseded personal values
-- (issue #71, platform migration 0058): the diff column only, gated by the
-- kernel's before-write hook on the log (only a scrub, only the diff). The grant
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
select ok(not has_table_privilege('public', 'audit.change_log',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on change_log');

-- Ownership: the worker's maintenance job runs the partition DDL ------------
-- (apps/worker/tests/test_maintenance.py; there are no SQL functions).
select is(
  (select pg_get_userbyid(relowner)::text from pg_class where oid = 'audit.change_log'::regclass),
  'erp_worker', 'the worker owns change_log (partition DDL)');
select is(
  (select count(*)::int from pg_inherits i join pg_class c on c.oid = i.inhrelid
    where i.inhparent = 'audit.change_log'::regclass
      and pg_get_userbyid(c.relowner) <> 'erp_worker'),
  0, 'the worker owns every partition (retention drops them)');
select ok(
  has_schema_privilege('erp_worker', 'audit', 'USAGE')
    and has_schema_privilege('erp_worker', 'audit', 'CREATE'),
  'worker may create partitions in the audit schema');
select ok(not pg_has_role('erp_engine', 'erp_worker', 'MEMBER'),
  'the engine never acts as the table owner');

-- Plain storage: no audit functions or triggers (issue #357) ------------------
select is(
  (select count(*)::int from pg_proc where pronamespace = 'audit'::regnamespace),
  0, 'the audit schema holds no SQL functions');
select is(
  (select count(*)::int from pg_trigger
    where not tgisinternal
      and (tgname = 'audit_change' or tgrelid = 'audit.change_log'::regclass)),
  0, 'no audit trigger remains: the engine writes and guards the log');
select has_column('audit', 'change_log', 'request_id', 'audit rows carry the request id');

-- Rows route to the right partition, far-future rows to default --------------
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

select * from finish();
rollback;
