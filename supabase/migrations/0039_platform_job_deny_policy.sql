-- Platform jobs: deny-by-default engine policy (issue #104 slice 2).
--
-- ``core.platform_job`` (migration 0038) is platform-global with no tenant
-- column: tenant-scoped engine sessions must never read it (tenant admins
-- cannot read platform jobs). RLS with no policy at all denies every row,
-- but the pgTAP isolation suite (``009_tenant_isolation_test.sql``) treats
-- a policy-less table as a bug, so this states the denial explicitly: the
-- policy exists and matches nothing. Only owner-level platform paths (the
-- platform API and the ``erp`` CLI, both guarded by the platform_admin
-- claim) touch the table; they bypass RLS like every other owner path.
set lock_timeout = '5s';

create policy platform_no_engine_access on core.platform_job
  for all to erp_engine
  using (false)
  with check (false);

comment on policy platform_no_engine_access on core.platform_job is
  'Fail-closed by design (issue #104): engine sessions, however scoped,'
  ' see no platform job rows. Operators read them through owner-level'
  ' platform paths guarded by the platform_admin claim.';
