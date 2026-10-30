-- Core tenancy tables (ARCHITECTURE.md §5, §6.1, §15.1). Forward-only (never edit 0001–0003).
--
-- Platform tables, not documents: they get no tenant_id-on-every-row helper
-- (core.create_entity_table), but RLS is still enabled and forced on each of
-- them, client roles get no grants, and only erp_engine is granted access.
set lock_timeout = '5s';

-- Tenants. A row's own id is the tenant, so the policy matches id (not
-- tenant_id) against app.tenant_id: the engine reads only the current tenant.
create table core.tenant (
  id uuid constraint pk_tenant primary key default core.uuid_v7(),
  name text not null constraint ck_tenant_name_length check (char_length(name) between 1 and 200),
  slug text not null constraint uq_tenant_slug unique check (char_length(slug) between 2 and 63),
  status text not null default 'active' constraint ck_tenant_status check (status in ('active', 'suspended')),
  created_at timestamptz not null default now(),
  modified_at timestamptz not null default now()
);

-- Users. One row per auth.users account; a user may belong to several tenants
-- via core.user_role. The active tenant is stored here (§15.1) so the access
-- token hook can stamp it into the JWT.
create table core."user" (
  id uuid constraint pk_user primary key
    constraint fk_user_id references auth.users (id) on delete cascade,
  active_tenant_id uuid constraint fk_user_active_tenant_id references core.tenant (id),
  display_name text constraint ck_user_display_name_length check (char_length(display_name) <= 200),
  created_at timestamptz not null default now()
);
create index ix_user_active_tenant_id on core."user" (active_tenant_id);

-- Roles are per tenant: the same name may exist in many tenants.
create table core.role (
  id uuid constraint pk_role primary key default core.uuid_v7(),
  tenant_id uuid not null constraint fk_role_tenant_id references core.tenant (id) on delete cascade,
  name text not null constraint ck_role_name_length check (char_length(name) between 1 and 100),
  description text,
  created_at timestamptz not null default now(),
  constraint uq_role_tenant_id_name unique (tenant_id, name)
);

-- Membership: which roles a user holds in which tenant. The primary key is
-- (tenant_id, user_id, role_id) so a user may hold several roles per tenant
-- and belong o several tenants.
create table core.user_role (
  tenant_id uuid not null constraint fk_user_role_tenant_id references core.tenant (id) on delete cascade,
  user_id uuid not null constraint fk_user_role_user_id references core."user" (id) on delete cascade,
  role_id uuid not null constraint fk_user_role_role_id references core.role (id) on delete cascade,
  granted_at timestamptz not null default now(),
  granted_by uuid constraint fk_user_role_granted_by references core."user" (id) on delete set null,
  constraint pk_user_role primary key (tenant_id, user_id, role_id)
);
create index ix_user_role_user_id on core.user_role (user_id);
create index ix_user_role_role_id on core.user_role (role_id);
create index ix_user_role_granted_by on core.user_role (granted_by);

-- Platform admins operate the deployment, not a tenant (§15.1). No tenant
-- column on purpose: membership here grants no tenant data access.
create table core.platform_admin (
  user_id uuid constraint pk_platform_admin primary key
    constraint fk_platform_admin_user_id references core."user" (id) on delete cascade,
  granted_by uuid constraint fk_platform_admin_granted_by references core."user" (id) on delete set null,
  granted_at timestamptz not null default now()
);

-- A membership must reference a role of the same tenant. RLS already scopes
-- engine writes to the current tenant; this trigger also protects
-- owner-level writes (migrations, backfills) that bypass RLS.
create or replace function core.check_user_role_tenant()
returns trigger language plpgsql set search_path = '' as $$
declare
  v_role_tenant uuid;
begin
  select r.tenant_id into v_role_tenant from core.role r where r.id = new.role_id;
  if v_role_tenant is null then
    raise exception 'user_role references missing or invisible role %', new.role_id
      using errcode = 'foreign_key_violation';
  elsif v_role_tenant is distinct from new.tenant_id then
    raise exception 'role % belongs to tenant %, cannot be granted in tenant %',
      new.role_id, v_role_tenant, new.tenant_id
      using errcode = 'check_violation';
  end if;
  return new;
end $$;

create trigger trg_user_role_before_check_tenant
  before insert or update on core.user_role
  for each row execute function core.check_user_role_tenant();

-- RLS: enabled and forced everywhere; engine-only policies.
alter table core.tenant enable row level security;
alter table core.tenant force row level security;
create policy tenant_isolation on core.tenant
  for all to erp_engine
  using (id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (id = nullif(current_setting('app.tenant_id', true), '')::uuid);

alter table core."user" enable row level security;
alter table core."user" force row level security;
-- A user row is visible in a tenant when it is that tenant's active row or
-- the user holds a role there. Writes must keep the row visible here, so a
-- write can never silently move a user out of the caller's tenant; switching
-- the active tenant additionally requires target membership, which the
-- session/switch-tenant endpoint verifies before updating.
create policy tenant_membership on core."user"
  for all to erp_engine
  using (
    active_tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid
    or exists (
      select 1 from core.user_role m
      where m.tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid
        and m.user_id = "user".id
    )
  )
  with check (
    active_tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid
    or exists (
      select 1 from core.user_role m
      where m.tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid
        and m.user_id = "user".id
    )
  );

alter table core.role enable row level security;
alter table core.role force row level security;
create policy tenant_isolation on core.role
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

alter table core.user_role enable row level security;
alter table core.user_role force row level security;
create policy tenant_isolation on core.user_role
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

alter table core.platform_admin enable row level security;
alter table core.platform_admin force row level security;
-- An engine session acts for one user (app.user_id); it may read only that
-- user's own admin flag. There is deliberately no insert/update/delete policy:
-- platform admins are provisioned by the database owner, never by engine writes.
create policy platform_admin_self_read on core.platform_admin
  for select to erp_engine
  using (user_id = nullif(current_setting('app.user_id', true), '')::uuid);

-- Grants: only what the engine needs. Tenant admins manage tenants, users,
-- roles and memberships through the engine; tenant deletion and platform
-- admin provisioning stay owner-only.
grant usage on schema core to erp_engine;
grant select, insert, update on core.tenant to erp_engine;
grant select, insert, update on core."user" to erp_engine;
grant select, insert, update, delete on core.role to erp_engine;
grant select, insert, update, delete on core.user_role to erp_engine;
grant select on core.platform_admin to erp_engine;
revoke all on core.tenant, core."user", core.role, core.user_role, core.platform_admin
  from public, anon, authenticated;

-- The token hook (§15.1) reads membership from server-controlled tables.
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'supabase_auth_admin') then
    grant select on core."user" to supabase_auth_admin;
    grant select on core.user_role to supabase_auth_admin;
    grant select on core.platform_admin to supabase_auth_admin;
  end if;
end $$;

revoke all on function core.check_user_role_tenant() from public, anon, authenticated;
grant execute on function core.check_user_role_tenant() to erp_engine;
