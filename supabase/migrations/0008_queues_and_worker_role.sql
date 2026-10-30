-- Queues (pgmq) and the worker role (ARCHITECTURE.md §13.1, §13.3).
-- Forward-only (never edit 0001–0007).
set lock_timeout = '5s';

-- pgmq 1.5.1 ships with the Supabase Postgres image. It lives in its own
-- schema so no queue object leaks into the Data API (api.schemas stays
-- ["public"] in supabase/config.toml).
create schema if not exists pgmq;
create extension if not exists pgmq with schema pgmq;

-- One queue per consumer type (§13.3). Non-partitioned (logged) tables:
-- messages survive a crash, with no pg_partman dependency. The
-- meta-guarded block keeps the migration re-runnable: existing queues
-- (and their messages) are never dropped or recreated.
do $$
begin
  if not exists (select 1 from pgmq.meta where queue_name = 'default') then
    perform pgmq.create_non_partitioned('default');
  end if;
  if not exists (select 1 from pgmq.meta where queue_name = 'long') then
    perform pgmq.create_non_partitioned('long');
  end if;
  if not exists (select 1 from pgmq.meta where queue_name = 'events') then
    perform pgmq.create_non_partitioned('events');
  end if;
  if not exists (select 1 from pgmq.meta where queue_name = 'webhooks') then
    perform pgmq.create_non_partitioned('webhooks');
  end if;
end $$;

-- Worker role: a platform login with no BYPASSRLS (the attribute is never
-- granted below), used only by the outbox dispatcher. The dispatcher reads
-- events.outbox across tenants but must NOT be able to read any business
-- table, so it gets no grants outside the pgmq schema and events.outbox.
do $$ begin
  if not exists (select 1 from pg_roles where rolname = 'erp_worker') then
    create role erp_worker with login password 'postgres';
  end if;
end $$;

-- Outbox access: SELECT the pending rows across tenants, UPDATE only
-- dispatched_at. The UPDATE grant is column-scoped, so a compromised
-- worker cannot rewrite event types or payloads.
grant usage on schema events to erp_worker;
grant select on events.outbox to erp_worker;
grant update (dispatched_at) on events.outbox to erp_worker;

-- Forced RLS still applies to erp_worker, and without tenant context the
-- tenant_isolation policy hides every row. These platform policies open
-- exactly the dispatch path, nothing else.
drop policy if exists worker_dispatch_select on events.outbox;
create policy worker_dispatch_select on events.outbox
  as permissive for select to erp_worker using (true);
drop policy if exists worker_dispatch_update on events.outbox;
create policy worker_dispatch_update on events.outbox
  as permissive for update to erp_worker using (true) with check (true);

-- Let the migration/test role act as the worker (same pattern as
-- erp_engine in 0003). No inheritance.
grant erp_worker to postgres with set true, inherit false;

-- pgmq lockdown: extension functions default to PUBLIC execute, and the
-- queue tables to owner-only. The Data API never exposes the pgmq schema,
-- but a client holding any database credential must still not be able to
-- send, read, or inspect queues directly.
revoke all on schema pgmq from public, anon, authenticated;
revoke all on all tables in schema pgmq from public, anon, authenticated;
revoke all on all functions in schema pgmq from public, anon, authenticated;
alter default privileges for role postgres in schema pgmq
  revoke all on tables from public, anon, authenticated;
alter default privileges for role postgres in schema pgmq
  revoke all on functions from public, anon, authenticated;

grant usage on schema pgmq to erp_worker;

-- pgmq functions run as the caller (security invoker), so the worker
-- also needs row access on the queue tables themselves. No grants go to
-- anon/authenticated (revoked above), and the Data API never exposes
-- this schema, so only the worker and the table owner can touch queues.
grant select, insert, update, delete on all tables in schema pgmq to erp_worker;
alter default privileges for role postgres in schema pgmq
  grant select, insert, update, delete on tables to erp_worker;

-- The dispatcher sends; read/archive on the same platform role cover
-- redelivery inspection and cleanup tooling. pop/delete stay revoked so
-- queued messages cannot be silently dropped. format_table_name and
-- validate_queue_name are pure helpers the granted functions call
-- internally, so they must be executable too.
do $$
declare
  r record;
begin
  for r in
    select p.oid
      from pg_proc p
      join pg_namespace n on n.oid = p.pronamespace
     where n.nspname = 'pgmq'
       and p.proname in ('send', 'read', 'archive', 'format_table_name', 'validate_queue_name')
  loop
    execute format('grant execute on function %s to erp_worker', r.oid::regprocedure);
  end loop;
end $$;

-- Wake-up for the dispatcher loop: a zero-payload notify per outbox row.
-- The dispatcher also polls, so a missed notify only delays delivery.
create or replace function events.notify_outbox()
returns trigger language plpgsql as $$
begin
  perform pg_notify('outbox_events', '');
  return new;
end $$;

drop trigger if exists trg_outbox_notify on events.outbox;
create trigger trg_outbox_notify
  after insert on events.outbox
  for each row execute function events.notify_outbox();
