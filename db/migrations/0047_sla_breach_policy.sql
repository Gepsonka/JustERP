-- 0047: formerly the standard tenant policy for the SLA breach log (issue #44).
--
-- The policies this file used to add were removed with row-level security
-- (issue #343): the engine scopes ``core.workflow_sla_breach`` by tenant_id
-- and engine-only access comes from grants. The file is kept so migration
-- numbering stays stable. Forward-only.

set lock_timeout = '5s';

revoke all on core.workflow_sla_breach from public;
