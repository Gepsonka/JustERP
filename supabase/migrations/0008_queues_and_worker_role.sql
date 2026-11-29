-- Queue transport and the worker role (ARCHITECTURE.md §13.1, §13.3).
-- Forward-only (never edit 0001–0007).
--
-- Plain-Postgres queues, no extensions: the platform needs no extension
-- beyond pgcrypto (epic #329). One table pair per queue
-- (``queue.q_<name>`` messages, ``queue.a_<name>`` archive) behind a
-- small ``queue.*`` function API, instead of one table keyed by queue
-- name: per-queue tables keep the grants exactly as narrow as before
-- (table privileges alone restrict ``erp_engine`` to the queues it sends
-- to, with no RLS and no in-function role checks), keep raw-table queries
-- in tests and tooling nearly identical, and avoid a hot shared table.
-- Column names (``msg_id``, ``read_ct``, ``enqueued_at``, ``vt``,
-- ``message``) mirror the queue extension this transport replaces, so the
-- worker change is mostly renames; the archive tables add
-- ``archived_at``.
--
-- Historical note (epic #329, no release yet so no data migration): this
-- file used a queue extension for the same queues. Fresh databases are
-- recreated (developer and agent databases alike); nothing here keeps
-- compatibility with the extension-named objects on purpose.
set lock_timeout = '5s';

-- Worker role: a platform login with no BYPASSRLS (the attribute is never
-- granted below), used only by the outbox dispatcher. The dispatcher reads
-- events.outbox across tenants but must NOT be able to read any business
-- table, so it gets no grants outside the queue schema and events.outbox.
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

-- Queue transport: one table pair per consumer type (§13.3).
-- Non-partitioned (logged) tables: messages survive a crash.
create schema if not exists queue;

-- Registry of known queues (doubles as the queue-name allowlist for the
-- dynamic SQL below): ``queue.create`` inserts here, the other functions
-- reject names missing here instead of failing on a missing relation.
-- Single source of truth for the queue-name rule: names are capped at 47
-- characters so the `q_`/`a_` table names never hit the 63-byte identifier
-- cap and silently collide. The registry CHECK, `create` and
-- `validate_queue_name` all use this; nothing else copies the rule.
create or replace function queue.valid_name_format(p_name text)
returns boolean
language sql immutable
set search_path = pg_catalog
as $$
  select p_name is not null
     and p_name ~ '^[a-zA-Z_][a-zA-Z0-9_]*$'
     and char_length(p_name) <= 47
$$;

create table if not exists queue.queues (
  name text primary key
    constraint ck_queues_name_format check (queue.valid_name_format(name)),
  created_at timestamptz not null default now()
);

-- Reject unknown or malformed queue names before any dynamic SQL runs.
-- Every queue function below calls this first, so a typo fails fast with
-- 22023 instead of leaking a "relation does not exist" error. Runs as the
-- owner (security definer, fixed search_path): senders only need EXECUTE
-- on it, never row access on the registry itself, so the engine grant
-- stays limited to the queues it sends to (see the module migrations).
create or replace function queue.validate_queue_name(p_queue text)
returns void
language plpgsql stable security definer
set search_path = pg_catalog
as $$
begin
  if not queue.valid_name_format(p_queue) then
    raise exception 'invalid queue name: %', p_queue using errcode = '22023';
  end if;
  if not exists (select 1 from queue.queues where name = p_queue) then
    raise exception 'unknown queue: %', p_queue using errcode = '22023';
  end if;
end $$;

-- Create a queue (registry row plus message + archive tables), creating
-- only what is missing: re-running never touches existing tables or their
-- messages, but a missing table pair for a registered name is recreated.
-- DDL needs CREATE on the schema, so only the owner can call it; module
-- migrations run as the owner.
create or replace function queue.create(p_queue text)
returns void
language plpgsql
set search_path = pg_catalog, public
as $$
begin
  if not queue.valid_name_format(p_queue) then
    raise exception 'invalid queue name: %', p_queue using errcode = '22023';
  end if;
  insert into queue.queues (name) values (p_queue)
  on conflict (name) do nothing;
  execute format(
    'create table if not exists queue.%I ('
    '  msg_id bigint generated always as identity primary key,'
    '  read_ct integer not null default 0,'
    '  enqueued_at timestamptz not null default now(),'
    '  vt timestamptz not null,'
    '  message jsonb)',
    'q_' || p_queue);
  execute format(
    'create table if not exists queue.%I ('
    '  msg_id bigint primary key,'
    '  read_ct integer not null default 0,'
    '  enqueued_at timestamptz not null default now(),'
    '  archived_at timestamptz not null default now(),'
    '  vt timestamptz not null,'
    '  message jsonb)',
    'a_' || p_queue);
end $$;

-- Enqueue a message, visible after ``p_delay_seconds`` (0: immediately).
-- Returns the message id. A negative delay is treated like 0 (visible at
-- once), matching plain ``clock_timestamp() + delay`` arithmetic.
create or replace function queue.send(
  p_queue text, p_message jsonb, p_delay_seconds integer default 0)
returns bigint
language plpgsql
set search_path = pg_catalog, public
as $$
declare
  v_msg_id bigint;
  v_delay integer := coalesce(p_delay_seconds, 0);
begin
  perform queue.validate_queue_name(p_queue);
  execute format(
    'insert into queue.%I (vt, message)'
    ' values (clock_timestamp() + make_interval(secs => $1::double precision), $2)'
    ' returning msg_id',
    'q_' || p_queue)
    using v_delay, p_message into v_msg_id;
  return v_msg_id;
end $$;

-- Read up to ``p_qty`` visible messages (``vt`` past), oldest first.
-- Claimed rows are locked with ``FOR UPDATE SKIP LOCKED`` (concurrent
-- readers never get the same message), ``read_ct`` is incremented and
-- ``vt`` is pushed ``p_vt`` seconds forward, so the message reappears if
-- the consumer dies before archiving it. Returns the new ``read_ct`` /
-- ``vt`` alongside the message.
--
-- Wall clock (``clock_timestamp()``), not ``now()``: a visibility lease is
-- a wall-clock lease, so it expires even inside a long transaction (the
-- runner holds messages across handler runs) and redelivery never depends
-- on transaction boundaries.
create or replace function queue.read(p_queue text, p_vt integer, p_qty integer)
returns table (
  msg_id bigint, read_ct integer, enqueued_at timestamptz,
  vt timestamptz, message jsonb)
language plpgsql
set search_path = pg_catalog, public
as $$
begin
  perform queue.validate_queue_name(p_queue);
  if p_qty is null or p_qty < 1 then
    raise exception 'qty must be positive, got %', p_qty using errcode = '22023';
  end if;
  if p_vt is null or p_vt < 0 then
    raise exception 'visibility timeout must not be negative, got %', p_vt
      using errcode = '22023';
  end if;
  return query execute format(
    'with claimed as ('
    '  select q.msg_id from queue.%I as q'
    '   where q.vt <= clock_timestamp()'
    '   order by q.msg_id asc limit $1'
    '   for update skip locked'
    ' )'
    ' update queue.%I as q'
    '    set vt = clock_timestamp() + make_interval(secs => $2::double precision),'
    '        read_ct = q.read_ct + 1'
    '   from claimed'
    '  where q.msg_id = claimed.msg_id'
    '  returning q.msg_id, q.read_ct, q.enqueued_at, q.vt, q.message',
    'q_' || p_queue, 'q_' || p_queue)
    using p_qty, p_vt;
end $$;

-- Move a message to the archive table (traceability over silent drops).
-- Returns true when a message was archived, false for an unknown id.
create or replace function queue.archive(p_queue text, p_msg_id bigint)
returns boolean
language plpgsql
set search_path = pg_catalog, public
as $$
declare
  v_archived integer;
begin
  perform queue.validate_queue_name(p_queue);
  execute format(
    'with moved as ('
    '  delete from queue.%I where msg_id = $1'
    '  returning msg_id, read_ct, enqueued_at, vt, message'
    ' )'
    ' insert into queue.%I (msg_id, read_ct, enqueued_at, vt, message)'
    ' select msg_id, read_ct, enqueued_at, vt, message from moved',
    'q_' || p_queue, 'a_' || p_queue)
    using p_msg_id;
  get diagnostics v_archived = row_count;
  return v_archived > 0;
end $$;

-- Delete a message without archiving. Returns true when a message was
-- deleted, false for an unknown id. Only the owner and the worker role
-- may call it (grants below); nothing in the normal consume path uses it.
create or replace function queue.delete(p_queue text, p_msg_id bigint)
returns boolean
language plpgsql
set search_path = pg_catalog, public
as $$
declare
  v_deleted integer;
begin
  perform queue.validate_queue_name(p_queue);
  execute format('delete from queue.%I where msg_id = $1', 'q_' || p_queue)
    using p_msg_id;
  get diagnostics v_deleted = row_count;
  return v_deleted > 0;
end $$;

-- Read and delete a single visible message (oldest first), for ops
-- tooling. Unlike ``read`` this takes no visibility lease and does not
-- bump ``read_ct``: the row is gone. Returns no row when empty.
create or replace function queue.pop(p_queue text)
returns table (
  msg_id bigint, read_ct integer, enqueued_at timestamptz,
  vt timestamptz, message jsonb)
language plpgsql
set search_path = pg_catalog, public
as $$
begin
  perform queue.validate_queue_name(p_queue);
  return query execute format(
    'with candidate as ('
    '  select q.msg_id from queue.%I as q'
    '   where q.vt <= clock_timestamp()'
    '   order by q.msg_id asc limit 1'
    '   for update skip locked'
    ' )'
    ' delete from queue.%I as q'
    '  using candidate'
    '  where q.msg_id = candidate.msg_id'
    '  returning q.msg_id, q.read_ct, q.enqueued_at, q.vt, q.message',
    'q_' || p_queue, 'q_' || p_queue);
end $$;

-- One queue per consumer type (§13.3). The guarded block keeps the
-- migration re-runnable: existing queues (and their messages) are never
-- dropped or recreated.
do $$
begin
  perform queue.create('default');
  perform queue.create('long');
  perform queue.create('events');
  perform queue.create('webhooks');
end $$;

-- Queue lockdown: extension-style default-public function rights must not
-- leak, and the Data API never exposes the queue schema, but a client
-- holding any database credential must still not be able to send, read,
-- or inspect queues directly.
revoke all on schema queue from public, anon, authenticated;
revoke all on all tables in schema queue from public, anon, authenticated;
revoke all on all sequences in schema queue from public, anon, authenticated;
revoke all on all functions in schema queue from public, anon, authenticated;
alter default privileges for role postgres in schema queue
  revoke all on tables from public, anon, authenticated;
alter default privileges for role postgres in schema queue
  revoke all on sequences from public, anon, authenticated;
alter default privileges for role postgres in schema queue
  revoke all on functions from public, anon, authenticated;

grant usage on schema queue to erp_worker;

-- The queue functions run as the caller (security invoker), so the worker
-- also needs row access on the queue tables themselves (plus USAGE on the
-- ``msg_id`` identity sequences, which table grants do not cover). No
-- grants go to anon/authenticated (revoked above), and the Data API never
-- exposes this schema, so only the worker and the table owner can touch
-- queues. Engine rights on the queues it sends to live in the optional
-- modules that enqueue from engine transactions (notifications on
-- ``q_default``, webhooks on ``q_webhooks``): the kernel grants the
-- engine nothing here.
grant select, insert, update, delete on all tables in schema queue to erp_worker;
-- The registry is owner-managed (`create` is owner-only and
-- `validate_queue_name` runs as the owner): the worker resolves names
-- through the definer check, so it needs no row access here. Without this
-- revoke the schema-wide grant above would let the worker delete a queue
-- row and break every later send to that queue.
revoke all on table queue.queues from erp_worker;
grant usage, select on all sequences in schema queue to erp_worker;
alter default privileges for role postgres in schema queue
  grant select, insert, update, delete on tables to erp_worker;
alter default privileges for role postgres in schema queue
  grant usage, select on sequences to erp_worker;

-- The dispatcher sends; the runner reads, archives and deletes. ``pop``
-- and ``create`` stay owner-only so queued messages cannot be silently
-- dropped and queues cannot be renamed out from under the consumers.
-- ``validate_queue_name`` is called internally by the granted functions,
-- so it must be executable too.
grant execute on function queue.send(text, jsonb, integer) to erp_worker;
grant execute on function queue.read(text, integer, integer) to erp_worker;
grant execute on function queue.archive(text, bigint) to erp_worker;
grant execute on function queue.delete(text, bigint) to erp_worker;
grant execute on function queue.validate_queue_name(text) to erp_worker;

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
