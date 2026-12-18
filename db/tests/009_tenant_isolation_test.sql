-- pgTAP: database side of tenant isolation (ARCHITECTURE.md §5, §6.4, §15.4; #343).
--
-- Tenant isolation is the engine's job (every query is scoped by tenant_id
-- in Python, proven by the Python isolation suite). The database keeps
-- constraints, triggers (see 055_tenant_integrity_test.sql) and the
-- sidecar's separation through grants, and this suite pins exactly that: no
-- table uses row-level security or policies (so they cannot creep back),
-- client roles hold no privileges, and erp_auth reaches only identity.* plus
-- core.token_claims. The suite fails loudly when a future
-- ticket adds a table, sequence, SECURITY DEFINER function or module
-- schema that breaks one of these.
--
-- Scope is discovered dynamically from pg_namespace, so a new module
-- schema is covered automatically. New platform schemas are NOT covered
-- automatically: they land in scope and fail until the next developer
-- classifies them in iso_excluded_schema below with a reason.
-- `public` is intentionally NOT excluded: every role can reach it by
-- default, so tenant data must never land there, and including it keeps
-- that guarantee checked.
--
-- Debugging: each test's offender set is its inner query — copy the
-- FROM/WHERE body out of this file and run it to list the offenders.
begin;
select plan(14);

-- Platform schemas: infrastructure with no tenant business data
-- (identity accounts, extension helpers, platform migration bookkeeping).
-- queue transport/client isolation is covered by
-- 007_queues_and_worker_test.sql, identity by 054_identity_test.sql.
create temporary view iso_excluded_schema(name) as
values ('identity'), ('extensions'), ('migrations'), ('queue');

create temporary view iso_scope_class(relid, schema_name, object_name, kind) as
select c.oid, n.nspname, c.relname, c.relkind::text
from pg_class c
join pg_namespace n on n.oid = c.relnamespace
-- Partitions are not independent tables (they inherit the parent's grants).
where c.relkind in ('r', 'p', 'S') and not c.relispartition
  and n.nspname not like 'pg\_%' and n.nspname <> 'information_schema'
  and n.nspname not in (select name from iso_excluded_schema);

-- Does the role hold any privilege on the relation, table-level or on a
-- single column? (has_table_privilege alone misses column grants.)
create function pg_temp.iso_has_any(p_role text, p_relid oid) returns boolean
language sql stable as $$
  select has_table_privilege(p_role, p_relid,
           'select, insert, update, delete, truncate, references, trigger')
      or has_any_column_privilege(p_role, p_relid, 'select, insert, update, references')
$$;

-- Row-level security is gone: no table (partitions included) in any
-- non-system schema has it enabled or forced, and no policy exists.
select is_empty(
  $$select n.nspname, c.relname from pg_class c
     join pg_namespace n on n.oid = c.relnamespace
    where (c.relrowsecurity or c.relforcerowsecurity)
      and n.nspname not like 'pg\_%' and n.nspname <> 'information_schema'$$,
  'no table has row-level security enabled or forced');
select is_empty(
  $$select 1 from pg_policy$$,
  'no row-level security policy exists');

-- Client roles get no privileges on in-scope tables: the engine is the
-- only path to business data (§6.4, §15.4), so even SELECT would let a
-- client skip field permissions and record rules.
select is_empty(
  $$select 1 from information_schema.role_table_grants g
    join iso_scope_class s on s.schema_name = g.table_schema
                          and s.object_name = g.table_name
   where s.kind in ('r', 'p') and g.grantee = 'PUBLIC'$$,
  'public have no privileges on in-scope tables');

-- ... nor on in-scope sequences (USAGE/SELECT/UPDATE would hand out naming
-- values or let clients drive sequences). Sequence privileges surface in
-- two places, so both are checked.
select is_empty(
  $$select 1 from information_schema.role_table_grants g
    join iso_scope_class s on s.schema_name = g.table_schema
                          and s.object_name = g.table_name
   where s.kind = 'S' and g.grantee = 'PUBLIC'$$,
  'public have no table privileges on in-scope sequences');
select is_empty(
  $$select 1 from information_schema.role_usage_grants g
    join iso_scope_class s on s.schema_name = g.object_schema
                          and s.object_name = g.object_name
   where s.kind = 'S' and g.grantee = 'PUBLIC'$$,
  'public have no usage on in-scope sequences');

-- ... and the client roles (when the database has them) hold nothing on any
-- in-scope table or sequence, tenant tables included.
select is_empty(
  $$select r.rolname, s.schema_name, s.object_name
      from pg_roles r, iso_scope_class s
     where r.rolname in ('anon', 'authenticated')
       and pg_temp.iso_has_any(r.rolname, s.relid)$$,
  'client roles hold no privileges on in-scope tables');
select is_empty(
  $$select r.rolname, s.schema_name, s.object_name
      from (select 'public'::name as rolname
            union all
            select rolname from pg_roles
             where rolname in ('anon', 'authenticated', 'erp_auth')) r
      cross join iso_scope_class s
     where s.kind in ('r', 'p')
       and exists (select 1 from pg_attribute a
                    where a.attrelid = s.relid and a.attname = 'tenant_id'
                      and not a.attisdropped)
       and pg_temp.iso_has_any(r.rolname, s.relid)$$,
  'no client role and not erp_auth can reach a table with a tenant_id column');

-- Role separation (#343): erp_auth (the BetterAuth sidecar) reaches only
-- identity.* and core.token_claims.
select is_empty(
  $$select n.nspname, c.relname from pg_class c
     join pg_namespace n on n.oid = c.relnamespace
    where n.nspname not in ('identity', 'information_schema', 'extensions')
      and n.nspname not like 'pg\_%'
      and c.relkind in ('r', 'p', 'v', 'm', 'f')
      and pg_temp.iso_has_any('erp_auth', c.oid)$$,
  'erp_auth has no privileges outside identity.*');
select is_empty(
  $$select p.oid::regprocedure from pg_proc p
     join pg_namespace n on n.oid = p.pronamespace
    where n.nspname not in ('identity', 'information_schema', 'extensions')
      and n.nspname not like 'pg\\_%'
      and p.oid <> 'core.token_claims(uuid)'::regprocedure
      and exists (select 1 from aclexplode(p.proacl) x
                   where x.grantee = 'erp_auth'::regrole and x.privilege_type = 'EXECUTE')$$,
  'erp_auth is granted no function outside identity except core.token_claims');
select is(
  has_function_privilege('erp_auth', 'core.token_claims(uuid)', 'execute'), true,
  'erp_auth can execute core.token_claims');
select table_privs_are('identity', 'user', 'erp_auth',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'erp_auth manages identity users');

-- Every SECURITY DEFINER function in an in-scope schema pins search_path:
-- an unpinned definer function runs with the caller's search_path and
-- lets any object in that path hijack its name resolution.
select is(
  (select count(*)::int from pg_proc p
    join pg_namespace n on n.oid = p.pronamespace
   where n.nspname in (select schema_name from iso_scope_class)
     and p.prosecdef
     and (p.proconfig is null or not (p.proconfig::text like '%search_path%'))),
  0, 'every SECURITY DEFINER function in scope has a fixed search_path');

-- PUBLIC holds EXECUTE on none of those functions.
select is(
  (select count(*)::int from pg_proc p
    join pg_namespace n on n.oid = p.pronamespace
   where n.nspname in (select schema_name from iso_scope_class)
     and p.prosecdef and has_function_privilege('public', p.oid, 'execute')),
  0, 'PUBLIC has no EXECUTE on SECURITY DEFINER functions in scope');

-- Global-table allowlist: the ONLY in-scope tables without a tenant_id
-- column. Each carries no tenant data: module/entity catalogs and install
-- ledgers shared by every tenant (engine-only), and tenancy roots (the
-- engine scopes them by membership — see 003_tenancy_test.sql). A new table
-- without tenant_id fails here until its owner names it below with a
-- reason: no table is ever exempt by accident.
select is(
  (select count(*)::int from iso_scope_class s
   where s.kind in ('r', 'p')
     and not exists (select 1 from pg_attribute a
                      where a.attrelid = s.relid and a.attname = 'tenant_id'
                        and not a.attisdropped)
     and (s.schema_name, s.object_name) not in (
       ('meta', 'entity'), ('meta', 'field'), ('meta', 'view'), ('meta', 'patch'),
       ('meta', 'installed_module'), ('meta', 'metadata_version'),
       ('meta', 'module_migrations'),
       -- Runtime frontend bundle catalog from issue #67 (platform state
       -- like installed_module: validated code references, no tenant data).
       ('meta', 'frontend_bundle'),
       -- Workflow definitions from issue #44 (module catalog, like
       -- entities and views: shared by every tenant, engine-only).
       ('meta', 'workflow'),
       -- Permission catalog from issue #26 (absent on branches without it;
       -- unused allowlist entries are harmless, so either merge order passes).
       ('meta', 'permission'), ('meta', 'record_rule'),
       ('core', 'tenant'), ('core', 'user'), ('core', 'platform_admin'),
       -- Platform job ledger from issue #104 (platform-global by design:
       -- no tenant column).
       ('core', 'platform_job'))),
  0, 'every table without tenant_id is a named global-table allowlist entry');

select * from finish();
rollback;
