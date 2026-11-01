-- Webhooks module storage (issues #55, #222, ARCHITECTURE.md §9.11, §13.4).
--
-- Strict absence: everything the optional `webhooks` module needs lives
-- here in its own migration under schema `webhooks` — never in the
-- platform migrations (0027/0028/0029 were rewritten as no-ops when the
-- feature moved out of the kernel; the project has no release, so no
-- data migration: a build without this module has none of these tables).
--
-- webhooks.webhook_subscription is a metadata-driven entity (Tenant Admin
-- only): title, target URL, event types, active flag. The signing secret
-- lives in webhooks.webhook_secret — a table with no metadata entity, so
-- the generic read API can never return ciphertext. webhooks.delivery_log
-- is the admin-visible retry ledger: one row per subscription × event.
-- Secrets never appear there — only status codes, truncated errors and
-- truncated response bodies.
--
-- The fan-out handler and the deliver job run inside engine transactions
-- (erp_engine role) and enqueue through pgmq.send, so they need EXECUTE
-- on the send overloads plus INSERT/SELECT on the `webhooks` queue table
-- (pgmq.send runs as the caller and builds a dynamic INSERT). Reads and
-- archives stay worker-only. The queue itself is kernel transport
-- (platform migration 0008 creates it); the guarded block below keeps
-- this migration self-sufficient when the module installs on its own.

create schema if not exists webhooks;

select core.create_entity_table('webhooks', 'webhook_subscription', false);

alter table webhooks.webhook_subscription
  add column if not exists title text not null,
  add column if not exists target_url text not null,
  add column if not exists event_types text[] not null default '{}',
  add column if not exists active boolean not null default true;

select core.apply_entity_standards('webhooks', 'webhook_subscription', false);

-- Signing secrets: engine-only, tenant-scoped, no generic API surface.
create table if not exists webhooks.webhook_secret (
  subscription_id uuid primary key
    references webhooks.webhook_subscription (id) on delete cascade,
  tenant_id uuid not null,
  secret_cipher text not null,
  created_at timestamptz not null default now(),
  rotated_at timestamptz
);

alter table webhooks.webhook_secret enable row level security;
alter table webhooks.webhook_secret force row level security;
drop policy if exists tenant_isolation on webhooks.webhook_secret;
create policy tenant_isolation on webhooks.webhook_secret
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

grant usage on schema webhooks to erp_engine;
grant select, insert, update, delete on webhooks.webhook_secret to erp_engine;
revoke all on webhooks.webhook_secret from public, anon, authenticated;

create index if not exists ix_webhook_secret_tenant
  on webhooks.webhook_secret (tenant_id);

create table if not exists webhooks.delivery_log (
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

alter table webhooks.delivery_log enable row level security;
alter table webhooks.delivery_log force row level security;
drop policy if exists tenant_isolation on webhooks.delivery_log;
create policy tenant_isolation on webhooks.delivery_log
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

grant select, insert, update, delete on webhooks.delivery_log to erp_engine;
revoke all on webhooks.delivery_log from public, anon, authenticated;

create index if not exists ix_delivery_log_subscription
  on webhooks.delivery_log (tenant_id, subscription_id, created_at desc, delivery_id desc);
create index if not exists ix_delivery_log_retry
  on webhooks.delivery_log (tenant_id, status, next_attempt_at)
  where status in ('pending', 'failed');

-- Deleting a subscription stops its pending deliveries: cascade drops the
-- secret, and the trigger below parks in-flight rows as dead (they can no
-- longer be signed). Disabling flips pending rows to dead the same way.
create or replace function webhooks.subscription_cleanup()
returns trigger language plpgsql as $$
begin
  if TG_OP = 'DELETE' then
    update webhooks.delivery_log
       set status = 'dead',
           last_error = 'subscription deleted',
           next_attempt_at = null,
           updated_at = now()
     where tenant_id = OLD.tenant_id
       and subscription_id = OLD.id
       and status in ('pending', 'failed');
    return OLD;
  end if;
  if TG_OP = 'UPDATE'
     and OLD.active and not NEW.active then
    update webhooks.delivery_log
       set status = 'dead',
           last_error = 'subscription disabled',
           next_attempt_at = null,
           updated_at = now()
     where tenant_id = NEW.tenant_id
       and subscription_id = NEW.id
       and status in ('pending', 'failed');
  end if;
  return NEW;
end $$;

drop trigger if exists trg_webhook_subscription_cleanup on webhooks.webhook_subscription;
create trigger trg_webhook_subscription_cleanup
  after delete or update of active on webhooks.webhook_subscription
  for each row execute function webhooks.subscription_cleanup();

-- The `webhooks` queue is kernel transport (platform migration 0008), but
-- installing this module must work on its own: create it when missing,
-- before the engine grants below that reference its table.
do $$
begin
  if not exists (select 1 from pgmq.meta where queue_name = 'webhooks') then
    perform pgmq.create_non_partitioned('webhooks');
  end if;
end $$;

-- Engine-side enqueue for webhook jobs (fan-out + retry scheduling).
grant usage on schema pgmq to erp_engine;
grant execute on function pgmq.send(text, jsonb) to erp_engine;
grant execute on function pgmq.send(text, jsonb, integer) to erp_engine;
grant execute on function pgmq.send(text, jsonb, timestamp with time zone) to erp_engine;
grant execute on function pgmq.send(text, jsonb, jsonb) to erp_engine;
grant execute on function pgmq.send(text, jsonb, jsonb, integer) to erp_engine;
grant execute on function pgmq.send(text, jsonb, jsonb, timestamp with time zone) to erp_engine;
grant execute on function pgmq.format_table_name(text, text) to erp_engine;
grant insert, select on table pgmq.q_webhooks to erp_engine;
