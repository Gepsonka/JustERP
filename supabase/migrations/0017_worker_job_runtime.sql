-- Worker job runtime: idempotency, dead letters, schedule state (issue #30,
-- ARCHITECTURE.md §10.5, §13.3). The runner executes handlers inside engine
-- transactions (erp_engine role, app.tenant_id set, forced RLS); the worker
-- role itself never touches business tables (see 0008 and its pgTAP).
--
-- Manual rollback: drop tables events.schedule_state, events.dead_letters,
-- events.handler_deliveries; drop policy worker_tenant_list on core.tenant;
-- revoke select on core.tenant from erp_worker.
set lock_timeout = '5s';

-- Idempotency: one row per (tenant, handler, event), inserted in the same
-- transaction as the handler's side effects, so a redelivered event finds
-- the row and skips its side effects (§10.5: delivery is at least once).
-- Engine-only on purpose: only the engine transaction path may record a
-- delivery, so the runner cannot mark work done without doing it.
create table events.handler_deliveries (
  tenant_id uuid not null,
  handler text not null
    constraint ck_handler_deliveries_handler_length
    check (char_length(handler) between 1 and 300),
  event_id uuid not null,
  attempts int not null default 1
    constraint ck_handler_deliveries_attempts_positive check (attempts >= 1),
  first_seen_at timestamptz not null default now(),
  finished_at timestamptz,
  constraint pk_handler_deliveries primary key (tenant_id, handler, event_id)
);
create index ix_handler_deliveries_tenant_id_finished_at
  on events.handler_deliveries (tenant_id, finished_at);
alter table events.handler_deliveries enable row level security;
alter table events.handler_deliveries force row level security;
create policy tenant_isolation on events.handler_deliveries
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
grant select, insert, update, delete on events.handler_deliveries to erp_engine;
revoke all on events.handler_deliveries from public, anon, authenticated;

-- Dead letters: messages whose retries are exhausted, with the last error.
-- Covers both @on_event handlers (event_id set) and @job payloads
-- (event_id null). Written by the runner after the final attempt; readable
-- by the engine (admin UI later) and by the worker (ops cleanup).
create table events.dead_letters (
  id uuid constraint pk_dead_letters primary key default core.uuid_v7(),
  tenant_id uuid not null,
  queue text not null
    constraint ck_dead_letters_queue
    check (queue in ('default', 'long', 'events', 'webhooks')),
  handler text not null
    constraint ck_dead_letters_handler_length
    check (char_length(handler) between 1 and 300),
  event_id uuid,
  message jsonb not null default '{}'
    constraint ck_dead_letters_message_object check (jsonb_typeof(message) = 'object'),
  attempts int not null default 1
    constraint ck_dead_letters_attempts_positive check (attempts >= 1),
  last_error text not null
    constraint ck_dead_letters_last_error_length check (char_length(last_error) <= 5000),
  failed_at timestamptz not null default now()
);
create index ix_dead_letters_tenant_id_failed_at
  on events.dead_letters (tenant_id, failed_at desc);
alter table events.dead_letters enable row level security;
alter table events.dead_letters force row level security;
create policy tenant_isolation on events.dead_letters
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
create policy worker_dead_letters on events.dead_letters
  for all to erp_worker using (true) with check (true);
grant select, insert, update, delete on events.dead_letters to erp_engine;
grant select, insert, update, delete on events.dead_letters to erp_worker;
revoke all on events.dead_letters from public, anon, authenticated;

-- Schedule state: last enqueue per (schedule, tenant) for the @scheduled
-- loop. Leadership itself is a session-level pg_advisory_lock (no privilege
-- needed); this table stops a new leader re-enqueuing a tick the old leader
-- already fanned out. Written by the scheduler on the worker connection, in
-- the same transaction as the queue.send calls.
create table events.schedule_state (
  schedule text not null
    constraint ck_schedule_state_schedule_length
    check (char_length(schedule) between 1 and 300),
  tenant_id uuid not null,
  last_enqueued_at timestamptz,
  constraint pk_schedule_state primary key (schedule, tenant_id)
);
create index ix_schedule_state_tenant_id
  on events.schedule_state (tenant_id);
alter table events.schedule_state enable row level security;
alter table events.schedule_state force row level security;
create policy tenant_isolation on events.schedule_state
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
create policy worker_schedule_state on events.schedule_state
  for all to erp_worker using (true) with check (true);
grant select, insert, update, delete on events.schedule_state to erp_engine;
grant select, insert, update, delete on events.schedule_state to erp_worker;
revoke all on events.schedule_state from public, anon, authenticated;

-- Scheduler fan-out (per-tenant enqueue) needs the tenant list. The worker
-- role reads id + status only: no names, no slugs, no writes. The engine
-- policy on core.tenant is untouched.
grant usage on schema core to erp_worker;
grant select (id, status) on core.tenant to erp_worker;
create policy worker_tenant_list on core.tenant
  for select to erp_worker using (true);
