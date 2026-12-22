-- pgTAP: monthly partitioning for audit.change_log (issue #28, ARCHITECTURE.md
-- §19). Creating and dropping partitions is the worker's Python job and
-- writing and guarding the rows the engine's hooks (issue #357); this pins
-- the storage. Runs in a rolled-back transaction: rows created here never
-- reach the shared database.
begin;
select plan(14);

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

select ok(not has_table_privilege('public', 'audit.change_log',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on change_log');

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
