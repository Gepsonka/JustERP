-- 0020: let the worker role resolve the audit maintenance functions.
--
-- Why this file exists: 0019 granted EXECUTE on
-- audit.ensure_partitions(int) and audit.drop_expired_partitions(int) to
-- erp_worker only (the engine must stay append-only on the audit log), and
-- the daily audit.maintenance job opens its own worker-role connection for
-- those calls. But EXECUTE alone is not enough: resolving the names
-- requires USAGE on the audit schema, which erp_worker never had (the
-- first worker-role run failed with "permission denied for schema audit").
--
-- This grants USAGE ON SCHEMA audit to erp_worker and nothing else. USAGE
-- implies no table access: change_log keeps forced RLS with no worker
-- policy, and the table privileges are unchanged (engine keeps
-- SELECT + INSERT, worker keeps none). A previous revision of this number
-- granted the functions to erp_engine; that file was deleted unmerged and
-- its grants revoked, so the engine still cannot run either function.
--
-- Roll back by hand (needs a migration owner session):
--   REVOKE USAGE ON SCHEMA audit FROM erp_worker;

SET lock_timeout = '10s';
SET statement_timeout = '120s';

GRANT USAGE ON SCHEMA audit TO erp_worker;

RESET statement_timeout;
RESET lock_timeout;
