-- 0045: grants for the workflow engine tables (issue #44).
--
-- The engine role needs explicit table grants on ``meta.workflow`` (compiled into metadata)
-- and ``core.workflow_sla_breach`` (written by the SLA job over the
-- handler's engine transaction). Forward-only.

set lock_timeout = '5s';

grant usage on schema meta to erp_engine;
grant select, insert, update, delete on meta.workflow to erp_engine;

grant select, insert, update, delete on core.workflow_sla_breach to erp_engine;
