-- Harden internal tables: forced RLS + tenant isolation + engine grants.
-- Forward-only (never edit 0001).
set lock_timeout = '5s';

alter table audit.change_log enable row level security;
alter table audit.change_log force row level security;
drop policy if exists tenant_isolation on audit.change_log;
create policy tenant_isolation on audit.change_log
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
grant select, insert on audit.change_log to erp_engine;

alter table events.outbox enable row level security;
alter table events.outbox force row level security;
drop policy if exists tenant_isolation on events.outbox;
create policy tenant_isolation on events.outbox
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
grant select, insert, update on events.outbox to erp_engine;

grant usage on schema core, meta, audit, events to erp_engine;
