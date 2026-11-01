-- Configuration as code owns no tables (issue #224).
--
-- The engine reads and writes kernel-owned tables only (roles, profiles,
-- customizations, settings, tenant modules) through the kind interface in
-- `erp_core.config_kinds`; kinds for module-owned objects (webhook
-- subscriptions) live in their own module's tables. This file exists so
-- `erp modules install config_as_code` has a migrations dir to record
-- (the installer requires one per module); it is a deliberate no-op.
select 1;
