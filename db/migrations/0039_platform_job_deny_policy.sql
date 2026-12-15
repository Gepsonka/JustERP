-- Platform jobs: the engine has no access (issue #104 slice 2).
--
-- ``core.platform_job`` (migration 0038) is platform-global with no tenant
-- column: tenant-scoped engine sessions must never read it (tenant admins
-- cannot read platform jobs). Role separation is expressed with grants
-- (issue #343): erp_engine holds no privilege on the table, so any engine
-- statement against it fails. Only owner-level platform paths (the platform
-- API and the ``erp`` CLI, both guarded by the platform_admin claim) touch
-- the table.
set lock_timeout = '5s';

revoke all on core.platform_job from erp_engine;
