-- Webhook subscriptions (issue #55, ARCHITECTURE.md §13.4).
--
-- core.webhook_subscription is a metadata-driven entity (Tenant Admin
-- only): name, target URL, event types, active flag. The signing secret
-- lives in core.webhook_secret — a table with no metadata entity, so the
-- generic read API can never return ciphertext. Triggers below stop
-- pending deliveries when a subscription is disabled or deleted.

select core.create_entity_table('core', 'webhook_subscription', false);

alter table core.webhook_subscription
  add column if not exists target_url text,
  add column if not exists event_types text[] not null default '{}',
  add column if not exists active boolean not null default true;

-- New table: no rows yet, so tightening to NOT NULL is safe on re-run.
alter table core.webhook_subscription alter column target_url set not null;

select core.apply_entity_standards('core', 'webhook_subscription', false);

-- Signing secrets: engine-only, tenant-scoped, no generic API surface.
create table if not exists core.webhook_secret (
  subscription_id uuid primary key
    references core.webhook_subscription (id) on delete cascade,
  tenant_id uuid not null,
  secret_cipher text not null,
  created_at timestamptz not null default now(),
  rotated_at timestamptz
);

alter table core.webhook_secret enable row level security;
alter table core.webhook_secret force row level security;
drop policy if exists tenant_isolation on core.webhook_secret;
create policy tenant_isolation on core.webhook_secret
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

grant usage on schema core to erp_engine;
grant select, insert, update, delete on core.webhook_secret to erp_engine;
revoke all on core.webhook_secret from public, anon, authenticated;

create index if not exists ix_webhook_secret_tenant
  on core.webhook_secret (tenant_id);

-- Deleting a subscription stops its pending deliveries: cascade drops the
-- secret, and the trigger below parks in-flight rows as dead (they can no
-- longer be signed). Disabling flips pending rows to dead the same way.
create or replace function core.webhook_subscription_cleanup()
returns trigger language plpgsql as $$
begin
  if TG_OP = 'DELETE' then
    update events.delivery_log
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
    update events.delivery_log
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

drop trigger if exists trg_webhook_subscription_cleanup on core.webhook_subscription;
create trigger trg_webhook_subscription_cleanup
  after delete or update of active on core.webhook_subscription
  for each row execute function core.webhook_subscription_cleanup();
