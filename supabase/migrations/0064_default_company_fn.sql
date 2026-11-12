-- Caller-scoped default company lookup (issue #109).
--
-- `GET /api/v1/session/tenants` runs on the engine pool outside any
-- tenant scope (a tenant-scoped transaction would hide every other
-- tenant by RLS), and `core.company` is tenant-isolated, so a plain
-- join can never see the company row there. This helper resolves the
-- caller's own live default company per tenant instead: it only ever
-- returns the row for the given `(tenant, user)` pair, and NULL when
-- the reference is unset, points at another tenant, or the company is
-- soft-deleted — so a dead default reads back as "no company" instead
-- of 404ing every company-scoped read downstream.
set lock_timeout = '5s';

create or replace function core.my_default_company(p_tenant_id uuid, p_user_id uuid)
returns uuid
language sql
security definer
set search_path = pg_catalog, core
as $$
  select tm.default_company_id
  from core.tenant_member tm
  join core.company c
    on c.id = tm.default_company_id
   and c.tenant_id = tm.tenant_id
   and c.deleted_at is null
  where tm.tenant_id = p_tenant_id
    and tm.user_id = p_user_id
$$;

revoke all on function core.my_default_company(uuid, uuid) from public, anon, authenticated;
grant execute on function core.my_default_company(uuid, uuid) to erp_engine;

-- Manual rollback: drop function core.my_default_company(uuid, uuid);
