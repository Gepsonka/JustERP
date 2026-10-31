-- Role Profiles and Module Profiles (issue #92, slice 1).
-- Forward-only (never edit 0001–0031).
--
-- A Role Profile is a named bundle of roles: assigning it to users keeps
-- their memberships in sync when the bundle changes. Sync is a database
-- trigger, so it holds for engine writes, owner SQL and every future
-- management endpoint alike, and every synced row passes through the
-- audit trigger on core.user_role like a direct grant.
--
-- A Module Profile names blocked modules for the users assigned to it.
-- Enforcement is engine-side (navigation filter + grant gate); the tables
-- below only record the assignment.
--
-- ``core.user_role`` gains ``granted_via_profile_id`` provenance so sync
-- can tell its own rows apart from direct grants: dropping a role from a
-- profile removes only the profile-derived rows, never a direct grant of
-- the same role. The old (tenant_id, user_id, role_id) primary key would
-- forbid holding one role both directly and via a profile, so it is
-- replaced by two partial unique indexes (direct grants allow one row per
-- role; profile grants allow one row per role per profile).
--
-- Standard roles (``Administrator``, ``System Manager``) are seeded for
-- every tenant by an AFTER INSERT trigger, and backfilled below for
-- tenants that predate this migration; current ``Tenant Admin`` holders
-- receive both, preserving their access. ``All``/``Guest``, desk access
-- and home workspaces arrive with user types in a later slice.
set lock_timeout = '5s';

-- ---------------------------------------------------------------------------
-- 1. Profile tables.
-- ---------------------------------------------------------------------------
create table core.role_profile (
  id uuid constraint pk_role_profile primary key default core.uuid_v7(),
  tenant_id uuid not null constraint fk_role_profile_tenant_id references core.tenant (id) on delete cascade,
  name text not null constraint ck_role_profile_name_length check (char_length(name) between 1 and 100),
  description text,
  created_at timestamptz not null default now(),
  constraint uq_role_profile_tenant_id_name unique (tenant_id, name)
);

create table core.role_profile_role (
  tenant_id uuid not null constraint fk_role_profile_role_tenant_id references core.tenant (id) on delete cascade,
  profile_id uuid not null constraint fk_role_profile_role_profile_id references core.role_profile (id) on delete cascade,
  role_id uuid not null constraint fk_role_profile_role_role_id references core.role (id) on delete cascade,
  constraint uq_role_profile_role unique (profile_id, role_id)
);
create index ix_role_profile_role_role_id on core.role_profile_role (role_id);

create table core.user_role_profile (
  tenant_id uuid not null constraint fk_user_role_profile_tenant_id references core.tenant (id) on delete cascade,
  user_id uuid not null constraint fk_user_role_profile_user_id references core."user" (id) on delete cascade,
  profile_id uuid not null constraint fk_user_role_profile_profile_id references core.role_profile (id) on delete cascade,
  granted_at timestamptz not null default now(),
  constraint pk_user_role_profile primary key (tenant_id, user_id, profile_id)
);
create index ix_user_role_profile_profile_id on core.user_role_profile (profile_id);

create table core.module_profile (
  id uuid constraint pk_module_profile primary key default core.uuid_v7(),
  tenant_id uuid not null constraint fk_module_profile_tenant_id references core.tenant (id) on delete cascade,
  name text not null constraint ck_module_profile_name_length check (char_length(name) between 1 and 100),
  blocked_modules text[] not null default '{}',
  description text,
  created_at timestamptz not null default now(),
  constraint uq_module_profile_tenant_id_name unique (tenant_id, name)
);

create table core.user_module_profile (
  tenant_id uuid not null constraint fk_user_module_profile_tenant_id references core.tenant (id) on delete cascade,
  user_id uuid not null constraint fk_user_module_profile_user_id references core."user" (id) on delete cascade,
  profile_id uuid not null constraint fk_user_module_profile_profile_id references core.module_profile (id) on delete cascade,
  granted_at timestamptz not null default now(),
  constraint pk_user_module_profile primary key (tenant_id, user_id, profile_id)
);
create index ix_user_module_profile_profile_id on core.user_module_profile (profile_id);

-- ---------------------------------------------------------------------------
-- 2. Provenance on core.user_role (sync rows vs direct grants).
-- ---------------------------------------------------------------------------
alter table core.user_role
  add column granted_via_profile_id uuid
    constraint fk_user_role_granted_via_profile_id references core.role_profile (id) on delete cascade;
alter table core.user_role drop constraint pk_user_role;
-- Partial uniques replace the dropped PK: direct grants allow one row per
-- role (the NULL provenance column never compares equal, so the index is
-- scoped instead); profile grants allow one row per role per profile.
create unique index uq_user_role_direct on core.user_role (tenant_id, user_id, role_id)
  where granted_via_profile_id is null;
create unique index uq_user_role_via_profile on core.user_role (tenant_id, user_id, role_id, granted_via_profile_id)
  where granted_via_profile_id is not null;

-- ---------------------------------------------------------------------------
-- 3. Tenant-match guards (same convention as check_user_role_tenant).
-- ---------------------------------------------------------------------------
create or replace function core.check_profile_row_tenant()
returns trigger
language plpgsql set search_path = '' as $$
declare
  v_profile_tenant uuid;
begin
  select r.tenant_id into v_profile_tenant
    from core.role_profile r where r.id = new.profile_id;
  if v_profile_tenant is null then
    raise exception 'role profile % is missing or invisible', new.profile_id
      using errcode = 'foreign_key_violation';
  elsif v_profile_tenant is distinct from new.tenant_id then
    raise exception 'role profile % belongs to tenant %, cannot be used in tenant %',
      new.profile_id, v_profile_tenant, new.tenant_id
      using errcode = 'check_violation';
  end if;
  return new;
end $$;

create trigger trg_role_profile_role_before_check_tenant
  before insert or update on core.role_profile_role
  for each row execute function core.check_profile_row_tenant();

create or replace function core.check_profile_role_tenant()
returns trigger
language plpgsql set search_path = '' as $$
declare
  v_role_tenant uuid;
begin
  select r.tenant_id into v_role_tenant
    from core.role r where r.id = new.role_id;
  if v_role_tenant is null then
    raise exception 'role % is missing or invisible', new.role_id
      using errcode = 'foreign_key_violation';
  elsif v_role_tenant is distinct from new.tenant_id then
    raise exception 'role % belongs to tenant %, cannot be bundled in tenant %',
      new.role_id, v_role_tenant, new.tenant_id
      using errcode = 'check_violation';
  end if;
  return new;
end $$;

create trigger trg_role_profile_role_before_check_role_tenant
  before insert or update on core.role_profile_role
  for each row execute function core.check_profile_role_tenant();

create trigger trg_user_role_profile_before_check_tenant
  before insert or update on core.user_role_profile
  for each row execute function core.check_profile_row_tenant();

create or replace function core.check_module_profile_row_tenant()
returns trigger
language plpgsql set search_path = '' as $$
declare
  v_profile_tenant uuid;
begin
  select r.tenant_id into v_profile_tenant
    from core.module_profile r where r.id = new.profile_id;
  if v_profile_tenant is null then
    raise exception 'module profile % is missing or invisible', new.profile_id
      using errcode = 'foreign_key_violation';
  elsif v_profile_tenant is distinct from new.tenant_id then
    raise exception 'module profile % belongs to tenant %, cannot be used in tenant %',
      new.profile_id, v_profile_tenant, new.tenant_id
      using errcode = 'check_violation';
  end if;
  return new;
end $$;

create trigger trg_user_module_profile_before_check_tenant
  before insert or update on core.user_module_profile
  for each row execute function core.check_module_profile_row_tenant();

-- ---------------------------------------------------------------------------
-- 4. Profile → membership sync.
-- ---------------------------------------------------------------------------
-- A 3-arg reconcile briefly existed while this migration was drafted and
-- never shipped: drop it so only the 4-arg form below can resolve.
drop function if exists core.reconcile_profile_grants(uuid, uuid, uuid);
create or replace function core.reconcile_profile_grants(p_tenant_id uuid, p_user_id uuid, p_profile_id uuid, p_assigned boolean default true)
returns void
language plpgsql set search_path = '' as $$
begin
  -- Drop profile-derived rows whose role left the bundle. When the user is
  -- no longer assigned at all (p_assigned is false), every row derived
  -- from this profile goes, whether or not its role is still bundled.
  -- Direct grants (granted_via_profile_id IS NULL) are never touched, and
  -- neither are rows derived from other profiles.
  delete from core.user_role ur
  where ur.tenant_id = p_tenant_id
    and ur.user_id = p_user_id
    and ur.granted_via_profile_id = p_profile_id
    and (
      not p_assigned
      or not exists (
        select 1 from core.role_profile_role rpr
        where rpr.profile_id = p_profile_id and rpr.role_id = ur.role_id
      )
    );
  -- Add the bundle's roles to assigned users. A direct grant (or another
  -- profile's grant) of the same role coexists: the partial unique
  -- indexes scope each kind.
  if p_assigned then
    insert into core.user_role (tenant_id, user_id, role_id, granted_via_profile_id)
    select p_tenant_id, p_user_id, rpr.role_id, p_profile_id
    from core.role_profile_role rpr
    where rpr.profile_id = p_profile_id
    on conflict do nothing;
  end if;
end $$;

create or replace function core.sync_profile_grants()
returns trigger
language plpgsql set search_path = '' as $$
declare
  v_assignment record;
begin
  if TG_TABLE_NAME = 'role_profile_role' then
    -- The bundle changed: reconcile every assigned user. TG_OP INSERT,
    -- UPDATE and DELETE all land here; OLD/NEW agree on the profile for
    -- UPDATE (profile_id is part of no key, but a move is still one
    -- profile's loss and the table's gain — reconcile both sides).
    if TG_OP = 'DELETE' then
      for v_assignment in
        select tenant_id, user_id from core.user_role_profile where profile_id = OLD.profile_id
      loop
        perform core.reconcile_profile_grants(v_assignment.tenant_id, v_assignment.user_id, OLD.profile_id);
      end loop;
    else
      for v_assignment in
        select tenant_id, user_id from core.user_role_profile where profile_id = NEW.profile_id
      loop
        perform core.reconcile_profile_grants(v_assignment.tenant_id, v_assignment.user_id, NEW.profile_id);
      end loop;
      if TG_OP = 'UPDATE' and OLD.profile_id is distinct from NEW.profile_id then
        for v_assignment in
          select tenant_id, user_id from core.user_role_profile where profile_id = OLD.profile_id
        loop
          perform core.reconcile_profile_grants(v_assignment.tenant_id, v_assignment.user_id, OLD.profile_id);
        end loop;
      end if;
    end if;
    return coalesce(NEW, OLD);
  else
    -- user_role_profile: one user's assignment changed. Deleting the
    -- assignment revokes every synced row (p_assigned => false), even for
    -- roles that stay in the bundle for other assignees.
    if TG_OP = 'DELETE' then
      perform core.reconcile_profile_grants(OLD.tenant_id, OLD.user_id, OLD.profile_id, false);
      return OLD;
    else
      perform core.reconcile_profile_grants(NEW.tenant_id, NEW.user_id, NEW.profile_id);
      if TG_OP = 'UPDATE'
        and (OLD.tenant_id, OLD.user_id, OLD.profile_id)
            is distinct from (NEW.tenant_id, NEW.user_id, NEW.profile_id) then
        perform core.reconcile_profile_grants(OLD.tenant_id, OLD.user_id, OLD.profile_id, false);
      end if;
      return NEW;
    end if;
  end if;
end $$;

create trigger trg_role_profile_role_sync
  after insert or update or delete on core.role_profile_role
  for each row execute function core.sync_profile_grants();

create trigger trg_user_role_profile_sync
  after insert or update or delete on core.user_role_profile
  for each row execute function core.sync_profile_grants();

-- ---------------------------------------------------------------------------
-- 5. Standard roles: Administrator + System Manager per tenant.
-- ---------------------------------------------------------------------------
create or replace function core.seed_standard_roles()
returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  -- SECURITY DEFINER so tenant creation succeeds whatever tenant the
  -- creating session is scoped to: the seed rows belong to the NEW tenant,
  -- which the caller's RLS context cannot see yet. Grants stay explicit:
  -- the creator (or a backfill) inserts core.user_role rows.
  insert into core.role (tenant_id, name, description)
  values
    (NEW.id, 'Administrator', 'Tenant owner: full access, cannot be removed'),
    (NEW.id, 'System Manager', 'May manage roles, permissions and users')
  on conflict do nothing;
  return NEW;
end $$;

create trigger trg_tenant_seed_standard_roles
  after insert on core.tenant
  for each row execute function core.seed_standard_roles();

-- Backfill tenants that predate this migration, then grant both roles to
-- every current Tenant Admin holder (preserves their access; the creator
-- is not recorded, and Tenant Admin is the de-facto owner marker).
insert into core.role (tenant_id, name, description)
select t.id, r.name, r.description
from core.tenant t
cross join (values
  ('Administrator', 'Tenant owner: full access, cannot be removed'),
  ('System Manager', 'May manage roles, permissions and users')
) as r(name, description)
on conflict do nothing;

insert into core.user_role (tenant_id, user_id, role_id)
select distinct ur.tenant_id, ur.user_id, sr.id
from core.user_role ur
join core.role tr on tr.id = ur.role_id and tr.name = 'Tenant Admin'
join core.role sr on sr.tenant_id = ur.tenant_id and sr.name in ('Administrator', 'System Manager')
on conflict do nothing;

-- ---------------------------------------------------------------------------
-- 6. Administrator guardrails (issue #92 §Audit and safety).
-- ---------------------------------------------------------------------------
-- The tenant owner role cannot be removed while its tenant exists: cascade
-- deletes (tenant removal) see no tenant row and skip, so teardowns keep
-- working while stray or malicious deletes fail.
create or replace function core.protect_administrator_role()
returns trigger
language plpgsql set search_path = '' as $$
begin
  -- Table owners (migrations, backfills, test teardown) bypass the
  -- backstop: an owner can disable triggers outright, so the check only
  -- binds the engine role the application acts through.
  if current_user <> 'erp_engine' then
    if TG_OP = 'DELETE' then return OLD; else return NEW; end if;
  end if;
  if OLD.name = 'Administrator'
    and exists (select 1 from core.tenant t where t.id = OLD.tenant_id) then
    raise exception 'the Administrator role cannot be removed or renamed (tenant %)', OLD.tenant_id
      using errcode = 'check_violation';
  end if;
  if TG_OP = 'DELETE' then return OLD; else return NEW; end if;
end $$;

create trigger trg_role_protect_administrator
  before delete or update of name on core.role
  for each row execute function core.protect_administrator_role();

-- The last Administrator grant cannot go while the tenant exists: direct
-- and profile-derived grants count alike, so neither unassigning, profile
-- edits nor user deletion can orphan a tenant. Tenant cascades and test
-- teardown run as the table owner and bypass (see above); the check only
-- binds the engine role the application acts through.
create or replace function core.protect_last_administrator()
returns trigger
language plpgsql set search_path = '' as $$
declare
  v_is_admin boolean;
  v_admin_left boolean;
begin
  if current_user <> 'erp_engine' then
    if TG_OP = 'DELETE' then return OLD; else return NEW; end if;
  end if;
  select exists (
    select 1 from core.role r where r.id = OLD.role_id and r.name = 'Administrator'
  ) into v_is_admin;
  if not v_is_admin then
    return OLD;
  end if;
  if not exists (select 1 from core.tenant t where t.id = OLD.tenant_id) then
    return OLD;
  end if;
  select exists (
    select 1
    from core.user_role ur
    join core.role r on r.id = ur.role_id
    where ur.tenant_id = OLD.tenant_id
      and r.name = 'Administrator'
      and not (
        ur.user_id = OLD.user_id
        and ur.role_id = OLD.role_id
        and ur.granted_via_profile_id is not distinct from OLD.granted_via_profile_id
      )
  ) into v_admin_left;
  if not v_admin_left then
    raise exception 'cannot remove the last Administrator grant (tenant %)', OLD.tenant_id
      using errcode = 'check_violation';
  end if;
  if TG_OP = 'DELETE' then return OLD; else return NEW; end if;
end $$;

create trigger trg_user_role_protect_last_administrator
  before delete or update of role_id, user_id on core.user_role
  for each row execute function core.protect_last_administrator();

-- ---------------------------------------------------------------------------
-- 7. RLS (forced, tenant-scoped, engine-only) + audit.
-- ---------------------------------------------------------------------------
alter table core.role_profile enable row level security;
alter table core.role_profile force row level security;
create policy tenant_isolation on core.role_profile
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

alter table core.role_profile_role enable row level security;
alter table core.role_profile_role force row level security;
create policy tenant_isolation on core.role_profile_role
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

alter table core.user_role_profile enable row level security;
alter table core.user_role_profile force row level security;
create policy tenant_isolation on core.user_role_profile
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

alter table core.module_profile enable row level security;
alter table core.module_profile force row level security;
create policy tenant_isolation on core.module_profile
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

alter table core.user_module_profile enable row level security;
alter table core.user_module_profile force row level security;
create policy tenant_isolation on core.user_module_profile
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

grant usage on schema core to erp_engine;
grant select, insert, update, delete on
  core.role_profile, core.role_profile_role, core.user_role_profile,
  core.module_profile, core.user_module_profile
  to erp_engine;
revoke all on
  core.role_profile, core.role_profile_role, core.user_role_profile,
  core.module_profile, core.user_module_profile
  from public, anon, authenticated;

revoke all on function core.check_profile_row_tenant() from public, anon, authenticated;
grant execute on function core.check_profile_row_tenant() to erp_engine;
revoke all on function core.check_profile_role_tenant() from public, anon, authenticated;
grant execute on function core.check_profile_role_tenant() to erp_engine;
revoke all on function core.check_module_profile_row_tenant() from public, anon, authenticated;
grant execute on function core.check_module_profile_row_tenant() to erp_engine;
revoke all on function core.reconcile_profile_grants(uuid, uuid, uuid, boolean) from public, anon, authenticated;
grant execute on function core.reconcile_profile_grants(uuid, uuid, uuid, boolean) to erp_engine;
revoke all on function core.sync_profile_grants() from public, anon, authenticated;
grant execute on function core.sync_profile_grants() to erp_engine;
revoke all on function core.seed_standard_roles() from public, anon, authenticated;
grant execute on function core.seed_standard_roles() to erp_engine;
revoke all on function core.protect_administrator_role() from public, anon, authenticated;
grant execute on function core.protect_administrator_role() to erp_engine;
revoke all on function core.protect_last_administrator() from public, anon, authenticated;
grant execute on function core.protect_last_administrator() to erp_engine;

-- The new ALTER on user_role needs no extra grant: erp_engine already holds
-- full DML on the table, and the column inherits it.
drop trigger if exists audit_change on core.role_profile;
create trigger audit_change
  after insert or update or delete on core.role_profile
  for each row execute function audit.log_change();
drop trigger if exists audit_change on core.role_profile_role;
create trigger audit_change
  after insert or update or delete on core.role_profile_role
  for each row execute function audit.log_change();
drop trigger if exists audit_change on core.user_role_profile;
create trigger audit_change
  after insert or update or delete on core.user_role_profile
  for each row execute function audit.log_change();
drop trigger if exists audit_change on core.module_profile;
create trigger audit_change
  after insert or update or delete on core.module_profile
  for each row execute function audit.log_change();
drop trigger if exists audit_change on core.user_module_profile;
create trigger audit_change
  after insert or update or delete on core.user_module_profile
  for each row execute function audit.log_change();
drop trigger if exists audit_change on core.user_permission;
create trigger audit_change
  after insert or update or delete on core.user_permission
  for each row execute function audit.log_change();
