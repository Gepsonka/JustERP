-- Outbound webhook delivery log (issue #55, ARCHITECTURE.md §13.4).
-- Forward-only (never edit 0001–0026).
--
-- One row per subscription × event: the fan-out handler inserts it
-- idempotently on (subscription_id, event_id), the deliver job advances
-- it (pending → failed → … → succeeded|dead), and the admin log panel
-- reads it. Secrets never appear here — only status codes, truncated
-- errors and truncated response bodies.
--
-- The fan-out handler and the deliver job run inside engine transactions
-- (erp_engine role), so they need the same platform grants the runner
-- has: pgmq.send to enqueue delivery jobs from engine code. This grants
-- the minimum (USAGE + the send overloads), nothing else in pgmq.
set lock_timeout = '5s';

-- Engine-side enqueue for webhook jobs (fan-out + retry scheduling).
grant usage on schema pgmq to erp_engine;
do $$
declare
  r record;
begin
  for r in
    select p.oid
      from pg_proc p
      join pg_namespace n on n.oid = p.pronamespace
     where n.nspname = 'pgmq'
       and p.proname = 'send'
       and pg_get_function_identity_arguments(p.oid) in (
         'text, jsonb',
         'text, jsonb, integer'
       )
  loop
    execute format('grant execute on function %s to erp_engine', r.oid::regprocedure);
  end loop;
end $$;

create table if not exists events.delivery_log (
  id uuid primary key default core.uuid_v7(),
  tenant_id uuid not null,
  subscription_id uuid not null,
  event_id uuid not null,
  delivery_id uuid not null unique,
  event_type text not null,
  payload jsonb not null default '{}',
  status text not null default 'pending'
    check (status in ('pending', 'failed', 'succeeded', 'dead')),
  attempts integer not null default 0 check (attempts >= 0),
  next_attempt_at timestamptz,
  last_status_code integer,
  last_error text,
  last_response text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (subscription_id, event_id)
);

alter table events.delivery_log enable row level security;
alter table events.delivery_log force row level security;
drop policy if exists tenant_isolation on events.delivery_log;
create policy tenant_isolation on events.delivery_log
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

grant select, insert, update, delete on events.delivery_log to erp_engine;
revoke all on events.delivery_log from public, anon, authenticated;

create index if not exists ix_delivery_log_subscription
  on events.delivery_log (tenant_id, subscription_id, created_at desc, delivery_id desc);
create index if not exists ix_delivery_log_retry
  on events.delivery_log (tenant_id, status, next_attempt_at)
  where status in ('pending', 'failed');
