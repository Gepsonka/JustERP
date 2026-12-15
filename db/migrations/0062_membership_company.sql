-- Default company on the switcher payload (issue #109, ``ARCHITECTURE.md`` §17.7).
--
-- The app shell resolves the caller's company theme layer from the tenant
-- memberships it already fetches (`GET /api/v1/session/tenants`), instead
-- of a second boot request: `list_tenants` runs on the engine pool outside
-- any tenant scope, so it needs the narrow self-read path from 0016
-- extended to the caller's own `core.tenant_member` rows (settings only:
-- language, time zone, default company). Only the caller's own rows are
-- visible; the API selects just `default_company_id` from them, never
-- tenant data. As a side effect the `is_active` check in
-- `list_user_tenants` now sees real values (previously RLS-blind outside
-- a tenant scope), matching its documented hiding of deactivated
-- memberships.

create policy tenant_member_self_read on core.tenant_member
  for select to erp_engine
  using (user_id = nullif(current_setting('app.user_id', true), '')::uuid);

-- Manual rollback: drop policy tenant_member_self_read on core.tenant_member;
