-- Notifications module storage (issues #54, #225, ARCHITECTURE.md §9.11).
--
-- Strict absence: everything the optional `notifications` module needs
-- lives here in its own migration under schema `notifications` — never in
-- the platform migrations. A build without this module has none of these
-- tables (the project has no release, so no data migration from the old
-- `core.notification*` tables on the held `pi/issue-54` branch).
--
-- notifications.notification_template is a metadata-driven entity (Tenant
-- Admin only): one row per template key, tenant overrides for the shipped
-- YAML defaults (seeded by `on_install`). notifications.notification is a
-- plain engine table (one row per recipient, custom inbox API);
-- notifications.notification_email is the email outbox the worker drains.
-- notifications.recipient_email resolves a member's address from
-- identity."user" without exposing it to engine reads: it only answers for
-- users holding a role in the given tenant.

create schema if not exists notifications;

select core.create_entity_table('notifications', 'notification_template', false);

alter table notifications.notification_template
  add column if not exists template_key text,
  add column if not exists subject text,
  add column if not exists body_text text,
  add column if not exists body_html text,
  add column if not exists channels text[] not null default '{in_app}',
  add column if not exists link_entity text;

-- New table: no rows yet, so tightening to NOT NULL is safe on re-run.
alter table notifications.notification_template alter column template_key set not null;
alter table notifications.notification_template alter column subject set not null;
alter table notifications.notification_template alter column body_text set not null;

-- The human key hooks and workflows reference (`template="..."`);
-- hard-unique like the entity `name` (deleted rows keep their key).
alter table notifications.notification_template
  add constraint uq_notification_template_key unique (tenant_id, template_key);

select core.apply_entity_standards('notifications', 'notification_template', false);

-- One inbox row per recipient: the custom inbox API only ever reads a
-- caller's own rows, so this stays a plain table (no generic CRUD).
create table if not exists notifications.notification (
  id uuid primary key default core.uuid_v7(),
  tenant_id uuid not null,
  user_id uuid not null,
  template text not null,
  subject text not null,
  body_text text not null,
  body_html text,
  link_entity text,
  link_id uuid,
  read_at timestamptz,
  created_at timestamptz not null default now()
);

alter table notifications.notification enable row level security;
alter table notifications.notification force row level security;
drop policy if exists tenant_isolation on notifications.notification;
create policy tenant_isolation on notifications.notification
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

grant usage on schema notifications to erp_engine;
grant select, insert, update, delete on notifications.notification to erp_engine;
revoke all on notifications.notification from public, anon, authenticated;

create index if not exists ix_notification_inbox
  on notifications.notification (tenant_id, user_id, created_at desc, id desc);
create index if not exists ix_notification_unread
  on notifications.notification (tenant_id, user_id)
  where read_at is null;

-- Email outbox: one row per email-channel recipient. The worker's
-- `notifications.send_email` job owns the retry schedule and advances
-- `status` (queued → failed → … → sent|dead); bodies stay here so a
-- retry never re-renders the template.
create table if not exists notifications.notification_email (
  id uuid primary key default core.uuid_v7(),
  tenant_id uuid not null,
  notification_id uuid references notifications.notification (id) on delete set null,
  to_user_id uuid not null,
  to_email text not null,
  subject text not null,
  body_text text not null,
  body_html text,
  status text not null default 'queued'
    check (status in ('queued', 'sent', 'failed', 'dead')),
  attempts integer not null default 0,
  last_error text,
  next_attempt_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

alter table notifications.notification_email enable row level security;
alter table notifications.notification_email force row level security;
drop policy if exists tenant_isolation on notifications.notification_email;
create policy tenant_isolation on notifications.notification_email
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

grant select, insert, update, delete on notifications.notification_email to erp_engine;
revoke all on notifications.notification_email from public, anon, authenticated;

create index if not exists ix_notification_email_outbox
  on notifications.notification_email (tenant_id, status, next_attempt_at, id);

-- Member email lookup for the email channel. Runs as the owner so it
-- can read `identity."user"`, but only answers for users holding a role
-- in the tenant — never cross-tenant, never for strangers.
create or replace function notifications.recipient_email(p_tenant_id uuid, p_user_id uuid)
returns text language sql stable security definer
set search_path = pg_catalog, public as $$
  select u.email
    from identity."user" u
   where u.id = p_user_id
     and exists (
       select 1 from core.user_role m
        where m.tenant_id = p_tenant_id
          and m.user_id = p_user_id
     )
$$;

revoke all on function notifications.recipient_email(uuid, uuid) from public, anon, authenticated;
grant execute on function notifications.recipient_email(uuid, uuid) to erp_engine;

-- Notification retry enqueue: engine rights on the default queue
-- (issue #54: `0038_notification_enqueue_default` on the held branch).
-- The email job re-enqueues itself with a delay after a transient SMTP
-- failure (`notifications.send_email` → `enqueue_email_job` on
-- `default`). Like the webhook fanout, the engine connection needs table
-- rights: `queue.send` runs as the caller, so EXECUTE alone is not
-- enough. The engine only ever enqueues job rows, so this grants exactly
-- that: EXECUTE on send (plus the validate_queue_name helper it calls)
-- and INSERT plus a column-scoped SELECT on just `msg_id` (enough for
-- `insert ... returning msg_id`; the engine cannot read queued payloads).
-- Reads/archives stay worker-only.
grant usage on schema queue to erp_engine;
grant execute on function queue.send(text, jsonb, integer) to erp_engine;
grant execute on function queue.validate_queue_name(text) to erp_engine;
grant insert, select (msg_id) on table queue.q_default to erp_engine;
