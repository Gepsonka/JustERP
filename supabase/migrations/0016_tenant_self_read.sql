-- Tenant membership listing for the switcher (issue #146).
-- `GET /api/v1/session/tenants` runs on the engine pool outside any tenant
-- scope (a tenant-scoped transaction would hide every other tenant by RLS),
-- so the engine needs a narrow self-read path: a user may read their own
-- `core.user_role` rows and the `core.tenant` rows they hold a role in.
-- Only id/name/slug cross the tenant boundary (the API selects just those).
set lock_timeout = '5s';

create policy user_role_self_read on core.user_role
  for select to erp_engine
  using (user_id = nullif(current_setting('app.user_id', true), '')::uuid);

create policy tenant_member_read on core.tenant
  for select to erp_engine
  using (
    exists (
      select 1 from core.user_role m
      where m.tenant_id = tenant.id
        and m.user_id = nullif(current_setting('app.user_id', true), '')::uuid
    )
  );
