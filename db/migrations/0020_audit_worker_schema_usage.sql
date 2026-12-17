-- 0020: let the worker role resolve the audit schema.
--
-- The daily audit.maintenance job opens its own worker-role connection to
-- maintain the partitions of audit.change_log (0071 makes erp_worker their
-- owner). Resolving names in the schema needs USAGE on it, which erp_worker
-- never had (the first worker-role run failed with "permission denied for
-- schema audit").
--
-- Roll back by hand (needs a migration owner session):
--   REVOKE USAGE ON SCHEMA audit FROM erp_worker;

SET lock_timeout = '10s';
SET statement_timeout = '120s';

GRANT USAGE ON SCHEMA audit TO erp_worker;

RESET statement_timeout;
RESET lock_timeout;
