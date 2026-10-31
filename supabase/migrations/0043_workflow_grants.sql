-- 0043: grants for the workflow engine tables (issue #44).
--
-- RLS policies alone do not grant table privileges: the engine role
-- needs explicit grants on ``meta.workflow`` (compiled into metadata)
-- and ``core.workflow_sla_breach`` (written by the SLA job over the
-- handler's engine transaction). Forward-only.

set lock_timeout = '5s';

grant usage on schema meta to erp_engine;
grant select, insert, update, delete on meta.workflow to erp_engine;

grant select, insert, update, delete on core.workflow_sla_breach to erp_engine;
