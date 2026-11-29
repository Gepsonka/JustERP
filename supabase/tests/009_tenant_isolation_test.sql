-- pgTAP: tenant isolation safety net (ARCHITECTURE.md §5, §6.4, §15.4, §22, §23; issue #6).
--
-- Proves isolation in Postgres: RLS is enabled and forced on every table,
-- every tenant table is scoped by app.tenant_id, client roles hold no
-- privileges, and the engine/worker roles cannot bypass RLS. The suite
-- fails loudly when a future ticket adds a table, sequence, SECURITY
-- DEFINER function, or module schema that is not tenant-isolated.
--
-- Scope is discovered dynamically from pg_namespace, so a new module
-- schema is covered automatically. New Supabase platform schemas are NOT
-- covered automatically: they land in scope and fail until the next
-- developer classifies them in iso_excluded_schema below with a reason.
-- `public` is intentionally NOT excluded: PostgREST exposes it
-- (api.schemas stays ["public"]), so tenant data must never land there,
-- and including it keeps that guarantee checked.
--
-- Debugging: each test's offender set is its inner query — copy the
-- FROM/WHERE body out of this file and run it to list the offenders.
begin;
select plan(13);

-- Supabase platform schemas: infrastructure with no tenant business data
-- (auth identities, storage objects, realtime internals, extension helpers,
-- vault secrets, migration bookkeeping). queue transport/client isolation is
-- covered by 007_queues_and_worker_test.sql.
create temporary view iso_excluded_schema(name) as
values ('_realtime'), ('auth'), ('auth_hooks'), ('extensions'), ('graphql'),
       ('net'), ('pgbouncer'), ('queue'), ('realtime'), ('storage'),
       ('supabase_functions'), ('supabase_migrations'), ('vault');

create temporary view iso_scope_class(relid, schema_name, object_name, kind) as
select c.oid, n.nspname, c.relname, c.relkind::text
from pg_class c
join pg_namespace n on n.oid = c.relnamespace
-- Partitions are not independent tables: RLS is enforced through the
-- partitioned parent (audit.change_log since issue #28), so they are
-- out of scope here and covered by the parent's policy checks.
where c.relkind in ('r', 'p', 'S') and not c.relispartition
  and n.nspname not like 'pg\_%' and n.nspname <> 'information_schema'
  and n.nspname not in (select name from iso_excluded_schema);

-- The engine and the worker only ever see tenant rows through policies;
-- BYPASSRLS or superuser on either role would silently disable this suite.
select is((select rolbypassrls from pg_roles where rolname = 'erp_engine'), false,
  'erp_engine does not bypass RLS');
select is((select rolsuper from pg_roles where rolname = 'erp_engine'), false,
  'erp_engine is not a superuser');
select is((select rolbypassrls from pg_roles where rolname = 'erp_worker'), false,
  'erp_worker does not bypass RLS');
select is((select rolsuper from pg_roles where rolname = 'erp_worker'), false,
  'erp_worker is not a superuser');

-- RLS is enabled AND forced on every in-scope table (forced: the table
-- owner is not exempt either).
select is(
  (select count(*)::int from iso_scope_class s
    join pg_class c on c.oid = s.relid
   where s.kind in ('r', 'p') and not (c.relrowsecurity and c.relforcerowsecurity)),
  0, 'RLS is enabled and forced on every in-scope table');

-- Every in-scope table has at least one policy: RLS with no policy denies
-- every row to every role, including the engine, so a policy-less table is
-- always a bug (usually a table added without going through
-- core.create_entity_table or the catalog hardening).
select is(
  (select count(*)::int from iso_scope_class s
   where s.kind in ('r', 'p')
     and not exists (select 1 from pg_policy p where p.polrelid = s.relid)),
  0, 'every in-scope table has at least one RLS policy');

-- Every table carrying tenant rows is scoped by the tenant context: at
-- least one policy whose USING or WITH CHECK mentions app.tenant_id.
select is(
  (select count(*)::int from iso_scope_class s
   where s.kind in ('r', 'p')
     and exists (select 1 from pg_attribute a
                  where a.attrelid = s.relid and a.attname = 'tenant_id'
                    and not a.attisdropped)
     and not exists (select 1 from pg_policy p
                      where p.polrelid = s.relid
                        and (coalesce(pg_get_expr(p.polqual, p.polrelid), '') like '%app.tenant_id%'
                          or coalesce(pg_get_expr(p.polwithcheck, p.polrelid), '') like '%app.tenant_id%'))),
  0, 'every table with a tenant_id column has a policy scoped by app.tenant_id');

-- Client roles get no privileges on in-scope tables: the engine is the
-- only path to business data (§6.4, §15.4), so even SELECT would let a
-- client skip field permissions and record rules.
select is_empty(
  $$select 1 from information_schema.role_table_grants g
    join iso_scope_class s on s.schema_name = g.table_schema
                          and s.object_name = g.table_name
   where s.kind in ('r', 'p') and g.grantee in ('anon', 'authenticated')$$,
  'anon and authenticated have no privileges on in-scope tables');

-- ... nor on in-scope sequences (USAGE/SELECT/UPDATE would hand out naming
-- values or let clients drive sequences). Sequence privileges surface in
-- two places, so both are checked.
select is_empty(
  $$select 1 from information_schema.role_table_grants g
    join iso_scope_class s on s.schema_name = g.table_schema
                          and s.object_name = g.table_name
   where s.kind = 'S' and g.grantee in ('anon', 'authenticated')$$,
  'anon and authenticated have no table privileges on in-scope sequences');
select is_empty(
  $$select 1 from information_schema.role_usage_grants g
    join iso_scope_class s on s.schema_name = g.object_schema
                          and s.object_name = g.object_name
   where s.kind = 'S' and g.grantee in ('anon', 'authenticated')$$,
  'anon and authenticated have no usage on in-scope sequences');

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
-- ledgers shared by every tenant (engine-only), and tenancy roots guarded
-- by their own membership policies (tenant_isolation, tenant_membership,
-- platform_admin_self_read — see 003_tenancy_test.sql). A new table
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
       -- no tenant column; engine access is denied by an explicit
       -- fail-closed policy, operators use owner-level platform paths).
       ('core', 'platform_job'))),
  0, 'every table without tenant_id is a named global-table allowlist entry');

select * from finish();
rollback;
