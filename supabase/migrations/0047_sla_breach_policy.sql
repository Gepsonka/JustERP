-- 0047: standard tenant policy for the SLA breach log (issue #44).
--
-- Migration 0043 gave ``core.workflow_sla_breach`` an engine-true plus a
-- deny-all policy; pgTAP 009 requires the standard shape instead — one
-- ``tenant_isolation`` policy scoped by ``app.tenant_id`` for USING and
-- WITH CHECK (engine-only access still comes from grants, never from the
-- policy). Forward-only.

set lock_timeout = '5s';

drop policy if exists engine_all on core.workflow_sla_breach;
drop policy if exists tenant_isolation on core.workflow_sla_breach;
drop policy if exists deny_all on core.workflow_sla_breach;
create policy tenant_isolation on core.workflow_sla_breach
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

revoke all on core.workflow_sla_breach from public, anon, authenticated;
