-- Queue transport and the worker role (ARCHITECTURE.md §13.1, §13.3).
-- Forward-only (never edit 0001–0007).
--
-- Plain-Postgres queues, no extensions: the platform needs no extension
-- beyond pgcrypto (epic #329). One table pair per queue
-- (``queue.q_<name>`` messages, ``queue.a_<name>`` archive) behind the
-- Python queue API (``erp_core.queue``, issue #361), instead of one table
-- keyed by queue name: per-queue tables keep the grants exactly as narrow
-- as before (table privileges alone restrict ``erp_engine`` to the queues
-- it sends to), keep raw-table queries in tests and tooling nearly
-- identical, and avoid a hot shared table.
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

-- Worker role: a platform login (never a superuser), used only by the outbox dispatcher. The dispatcher reads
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

-- erp_worker holds no other table grants: the grants above open exactly the
-- dispatch path, nothing else.

-- Let the migration/test role act as the worker (same pattern as
-- erp_engine in 0003). No inheritance.
grant erp_worker to current_user with set true, inherit false;

-- Queue transport: one table pair per consumer type (§13.3).
-- Non-partitioned (logged) tables: messages survive a crash.
-- Plain storage (epic #364, issue #361): the queue operations (create,
-- send, read, archive, delete, pop and the name validation) live in
-- ``erp_core.queue``; Postgres keeps only the tables.
create schema if not exists queue;

-- Registry of known queues. Names are capped at 47 characters so the
-- `q_`/`a_` table names never hit the 63-byte identifier cap and silently
-- collide; ``erp_core.queue.valid_queue_name`` applies the same rule.
create table if not exists queue.queues (
  name text primary key
    constraint ck_queues_name_format check (
      name ~ '^[a-zA-Z_][a-zA-Z0-9_]*$' and char_length(name) <= 47),
  created_at timestamptz not null default now()
);

-- One queue per consumer type (§13.3): the registry row plus its message
-- (``q_``) and archive (``a_``) tables, the same shape
-- ``erp_core.queue.create_queue`` gives every later queue.
insert into queue.queues (name)
values ('default'), ('long'), ('events'), ('webhooks')
on conflict (name) do nothing;

create table if not exists queue.q_default (
  msg_id bigint generated always as identity primary key,
  read_ct integer not null default 0,
  enqueued_at timestamptz not null default now(),
  vt timestamptz not null,
  message jsonb);
create table if not exists queue.a_default (
  msg_id bigint primary key,
  read_ct integer not null default 0,
  enqueued_at timestamptz not null default now(),
  archived_at timestamptz not null default now(),
  vt timestamptz not null,
  message jsonb);
create table if not exists queue.q_long (like queue.q_default including all);
create table if not exists queue.a_long (like queue.a_default including all);
create table if not exists queue.q_events (like queue.q_default including all);
create table if not exists queue.a_events (like queue.a_default including all);
create table if not exists queue.q_webhooks (like queue.q_default including all);
create table if not exists queue.a_webhooks (like queue.a_default including all);

-- Queue lockdown: default-public rights must not leak: a client
-- holding any database credential must not be able to send, read, or
-- inspect queues directly.
revoke all on schema queue from public;
revoke all on all tables in schema queue from public;
revoke all on all sequences in schema queue from public;
alter default privileges for role current_user in schema queue
  revoke all on tables from public;
alter default privileges for role current_user in schema queue
  revoke all on sequences from public;

grant usage on schema queue to erp_worker;

-- The worker reads, archives and deletes messages, and sends (the outbox
-- dispatcher, retries): row access on the queue tables, plus USAGE on the
-- ``msg_id`` identity sequences, which table grants do not cover. No grants
-- go to public (revoked above), so only the worker and the table owner can
-- touch queues. Engine rights on the queues it sends to live in the
-- optional modules that enqueue from engine transactions (notifications on
-- ``q_default``, webhooks on ``q_webhooks``): the kernel grants the engine
-- nothing here.
grant select, insert, update, delete on all tables in schema queue to erp_worker;
-- The registry is owner-managed: creating a queue is DDL, so only the owner
-- creates queues. Without this revoke the schema-wide grant above would let
-- the worker delete a queue row.
revoke all on table queue.queues from erp_worker;
grant usage, select on all sequences in schema queue to erp_worker;
alter default privileges for role current_user in schema queue
  grant select, insert, update, delete on tables to erp_worker;
alter default privileges for role current_user in schema queue
  grant usage, select on sequences to erp_worker;

-- The dispatcher's wake-up (``outbox_events``) is published by the engine
-- after each committing transaction that wrote outbox rows
-- (``erp_core.outbox.publish_outbox``, issue #361): no trigger.
