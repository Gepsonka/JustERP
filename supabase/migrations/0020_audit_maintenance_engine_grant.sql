-- 0020: grant the audit maintenance functions to the engine role.
--
-- Why a second file: migrations are forward-only (skills/SUPABASE.md), so
-- the missing grant in 0019 is fixed here instead of editing 0019.
--
-- 0019 granted EXECUTE on audit.ensure_partitions(int) and
-- audit.drop_expired_partitions(int) to erp_worker only. But the daily
-- audit.maintenance job runs inside an engine transaction
-- (engine_transaction_for_job on the erp_engine role), so with only the
-- worker grant the scheduled run would die with "permission denied for
-- function". erp_engine already holds SELECT + INSERT on audit.change_log
-- and is the trusted server role (never a client role), so granting it
-- EXECUTE on these two SECURITY DEFINER functions keeps least privilege:
-- still revoked from PUBLIC, anon and authenticated.
--
-- Roll back by hand (needs a migration owner session):
--   REVOKE EXECUTE ON FUNCTION audit.ensure_partitions(int) FROM erp_engine;
--   REVOKE EXECUTE ON FUNCTION audit.drop_expired_partitions(int) FROM erp_engine;

SET lock_timeout = '10s';
SET statement_timeout = '120s';

GRANT EXECUTE ON FUNCTION audit.ensure_partitions(int) TO erp_engine;
GRANT EXECUTE ON FUNCTION audit.drop_expired_partitions(int) TO erp_engine;

RESET statement_timeout;
RESET lock_timeout;
